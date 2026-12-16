"""Phase 4: AgentWorkflow on a short-lived local Temporal dev server, with fake models (no cost).

Covers: a normal run, out of credits -> pause -> `resume` signal, stop while paused, stop
before the start, the turn limit, a non-retryable model error, continue-as-new, a worker
that is killed in the middle of a run, and a replay of saved histories (determinism).

Set WRITE_HISTORY_FIXTURE=1 to write tests/data/agent_workflow_history.json again after an
intended change of the workflow code.
"""

import asyncio
import base64
import json
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("temporalio")

from temporalio.client import WorkflowHistory  # noqa: E402
from temporalio.testing import WorkflowEnvironment  # noqa: E402
from temporalio.worker import Replayer  # noqa: E402

from coding_agent.durable import activities as acts  # noqa: E402
from coding_agent.durable.events import EventLog  # noqa: E402
from coding_agent.durable.workflows import AgentWorkflow, AgentWorkflowInput  # noqa: E402
from coding_agent.store import RunStore  # noqa: E402

from test_durable import raising_once  # noqa: E402
from test_loop import call, make_client, reply, text  # noqa: E402
from test_state import no_credits  # noqa: E402
from test_store import status_error  # noqa: E402

TEMPORAL = shutil.which("temporal")
FIXTURE = Path(__file__).parent / "data" / "agent_workflow_history.json"
QUEUE = "agents-wf-test"

needs_server = pytest.mark.skipif(TEMPORAL is None, reason="the temporal CLI is not installed")


def script():
    return [reply([text("I write the PRD."), call("a", "write_file", path="PRD.md", content="# PRD")], "tool_use"),
            reply([text("PRD done")])]


def wf_input(tmp_path, **extra):
    start = acts.StartAgentInput(run_dir=str(tmp_path / "run"), agent="backend", workspace=str(tmp_path / "ws"),
                                 task="Write the PRD.")
    return AgentWorkflowInput(start=start, options=acts.ModelOptions(provider="fake"), model_retry_initial_seconds=0.1, **extra)


def kinds(tmp_path):
    return [e["kind"] for e in EventLog(tmp_path / "run").read("backend")]


class Clients:
    """The worker asks for a client on every model turn; a test can swap it."""

    def __init__(self, client):
        self.now = client

    def __call__(self, provider):
        return self.now


async def wait_for(predicate, seconds=15.0):
    for _ in range(int(seconds / 0.05)):
        if await predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


def with_server(test):
    async def go():
        async with await WorkflowEnvironment.start_local(dev_server_existing_path=TEMPORAL, ip="127.0.0.1", ui=False) as env:
            return await test(env)

    return asyncio.run(go())


def worker(env, clients):
    return acts.make_worker(env.client, QUEUE, acts.AgentActivities(clients), workflows=[AgentWorkflow])


@needs_server
def test_normal_run(tmp_path):
    async def test(env):
        async with worker(env, Clients(make_client(*script()))):
            handle = await env.client.start_workflow(AgentWorkflow.run, wf_input(tmp_path), id="wf-normal", task_queue=QUEUE)
            summary = await handle.result()
            progress = await handle.query(AgentWorkflow.progress)
            return summary, progress

    summary, progress = with_server(test)
    assert (summary.status, summary.turn, summary.files_written) == ("done", 2, ["PRD.md"])
    assert progress["summary"]["status"] == "done" and progress["paused"] is None
    assert (tmp_path / "ws" / "PRD.md").read_text() == "# PRD"
    assert kinds(tmp_path)[0] == "start" and kinds(tmp_path)[-1] == "done"


@needs_server
def test_out_of_credits_pauses_until_resume(tmp_path):
    async def test(env):
        clients = Clients(raising_once(no_credits(), *script()))
        async with worker(env, clients):
            handle = await env.client.start_workflow(AgentWorkflow.run, wf_input(tmp_path), id="wf-credits", task_queue=QUEUE)

            async def paused():
                return (await handle.query(AgentWorkflow.progress))["paused"] == "out_of_credits"

            await wait_for(paused)
            before = list(RunStore(tmp_path / "run").state_keys("backend"))
            await handle.signal(AgentWorkflow.resume)  # "the credits were added"
            summary = await handle.result()
            history = await handle.fetch_history()
            return summary, before, history

    summary, before, history = with_server(test)
    assert len(before) == 1  # paused before any turn was saved
    assert summary.status == "done" and summary.turn == 2
    log = kinds(tmp_path)
    assert log.index("api_error") < log.index("paused") < log.index("resumed") < log.index("turn")
    if os.environ.get("WRITE_HISTORY_FIXTURE") == "1":
        FIXTURE.parent.mkdir(exist_ok=True)
        FIXTURE.write_text(json.dumps(sanitized(json.loads(history.to_json()), str(tmp_path)), indent=1))
    asyncio.run(Replayer(workflows=[AgentWorkflow]).replay_workflow(history))  # the fresh history replays


@needs_server
def test_stop_while_paused_keeps_a_resumable_state(tmp_path):
    async def test(env):
        async with worker(env, Clients(raising_once(no_credits(), *script()))):
            handle = await env.client.start_workflow(AgentWorkflow.run, wf_input(tmp_path), id="wf-stop-paused", task_queue=QUEUE)

            async def paused():
                return (await handle.query(AgentWorkflow.progress))["paused"] is not None

            await wait_for(paused)
            await handle.signal(AgentWorkflow.stop)
            return await handle.result()

    summary = with_server(test)
    assert (summary.status, summary.phase, summary.turn) == ("stopped", "model", 0)
    assert "resumed" not in kinds(tmp_path)


@needs_server
def test_stop_before_the_first_turn(tmp_path):
    async def test(env):
        client = make_client(*script())
        async with worker(env, Clients(client)):
            handle = await env.client.start_workflow(AgentWorkflow.run, wf_input(tmp_path), id="wf-stop", task_queue=QUEUE,
                                                     start_signal="stop")
            return await handle.result(), client

    summary, client = with_server(test)
    assert (summary.status, summary.turn) == ("stopped", 0) and not client.requests


@needs_server
def test_turn_limit_and_bad_request(tmp_path):
    async def test(env):
        clients = Clients(make_client(*script()))
        async with worker(env, clients):
            limited = await env.client.execute_workflow(AgentWorkflow.run, wf_input(tmp_path / "a", max_turns=1),
                                                        id="wf-limit", task_queue=QUEUE)
            clients.now = raising_once(status_error(400, "messages: bad field"))
            failed = await env.client.execute_workflow(AgentWorkflow.run, wf_input(tmp_path / "b"),
                                                       id="wf-bad", task_queue=QUEUE)
            return limited, failed

    limited, failed = with_server(test)
    assert (limited.status, limited.turn, limited.phase) == ("max_turns", 1, "model")
    assert (failed.status, failed.error_kind) == ("api_error", "bad_request")
    state = RunStore(tmp_path / "b" / "run").get_state(failed.state_key)
    assert state.status == "api_error" and state.phase == "model"  # the CLI or a new workflow can continue it


@needs_server
def test_continue_as_new_keeps_the_run_going(tmp_path):
    responses = [reply([call(f"r{i}", "read_file", path=".")], "tool_use") for i in range(3)] + [reply([text("done")])]

    async def test(env):
        async with worker(env, Clients(make_client(*responses))):
            handle = await env.client.start_workflow(AgentWorkflow.run, wf_input(tmp_path, continue_after_turns=1),
                                                     id="wf-can", task_queue=QUEUE)
            summary = await handle.result()
            runs = []
            async for execution in env.client.list_workflows("WorkflowId = 'wf-can'"):
                runs.append(execution.run_id)
            return summary, runs

    summary, runs = with_server(test)
    assert (summary.status, summary.turn) == ("done", 4)
    assert kinds(tmp_path).count("continued") == 3 and kinds(tmp_path).count("start") == 1
    assert len(set(runs)) >= 2  # several runs of one workflow id (the list can lag behind the last ones)


@needs_server
def test_worker_killed_in_the_middle_of_a_run(tmp_path):
    """Worker A runs the first turn and the tool call, then dies while it retries the second turn.
    Worker B starts later with an empty cache: it replays the history and finishes the run."""

    async def test(env):
        first = make_client(script()[0])
        inner = first.messages.stream

        def stream(**kwargs):
            if first.responses:
                return inner(**kwargs)
            raise status_error(503)  # worker A only ever sees an outage after its first turn

        first.messages = type(first.messages)(stream=stream)
        handle = None
        async with worker(env, Clients(first)):
            handle = await env.client.start_workflow(AgentWorkflow.run, wf_input(tmp_path), id="wf-kill", task_queue=QUEUE)

            async def failing_turn_two():
                return "observe" in kinds(tmp_path) and "api_error" in kinds(tmp_path)

            await wait_for(failing_turn_two)
        # worker A is gone. The workflow waits on the server; nothing is lost.
        second = make_client(reply([text("PRD done")]))
        async with worker(env, Clients(second)):
            summary = await handle.result()
        return summary, second

    summary, second = with_server(test)
    assert (summary.status, summary.turn, summary.files_written) == ("done", 2, ["PRD.md"])
    assert (tmp_path / "ws" / "PRD.md").read_text() == "# PRD"
    assert len(second.requests) == 1  # worker B made only the missing turn
    assert "retry" in kinds(tmp_path)


def sanitized(value, local_prefix):
    """The history without local paths and host names: payloads are base64 JSON, so they are decoded first."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key == "data" and isinstance(item, str):
                try:
                    decoded = base64.b64decode(item, validate=True).decode("utf-8")
                except (ValueError, UnicodeDecodeError):
                    out[key] = item
                    continue
                out[key] = base64.b64encode(decoded.replace(local_prefix, "/tmp/fixture").encode()).decode()
            elif key == "identity":
                out[key] = "worker@fixture"
            elif key == "stackTrace":
                out[key] = ""
            elif key == "name" and isinstance(item, str) and "@" in item:  # a sticky task queue: pid@host-id
                out[key] = "sticky@fixture"
            else:
                out[key] = sanitized(item, local_prefix)
        return out
    if isinstance(value, list):
        return [sanitized(item, local_prefix) for item in value]
    return value


@pytest.mark.skipif(not FIXTURE.is_file(), reason="no saved history yet")
def test_saved_history_still_replays():
    """A change to the workflow code that breaks determinism fails here, before it breaks a running workflow."""
    history = WorkflowHistory.from_json("wf-credits", FIXTURE.read_text())
    asyncio.run(Replayer(workflows=[AgentWorkflow]).replay_workflow(history))
