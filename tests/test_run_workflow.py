"""Phase 5: RunWorkflow (the whole flow) on a short-lived local dev server, with fake models (no cost).

Each agent gets its own fake script. The fake client finds the agent by its system prompt,
because the three stage-2 agents run at the same time.
"""

import asyncio
import shutil
import threading
from collections import defaultdict
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("temporalio")

from temporalio.client import WorkflowFailureError  # noqa: E402
from temporalio.testing import WorkflowEnvironment  # noqa: E402
from temporalio.worker import Replayer  # noqa: E402

from coding_agent.agents import get_agent  # noqa: E402
from coding_agent.design_library import load_library  # noqa: E402
from coding_agent.durable import activities as acts  # noqa: E402
from coding_agent.durable.events import EventLog  # noqa: E402
from coding_agent.durable.workflows import AgentWorkflow, RunInput, RunWorkflow  # noqa: E402

from test_loop import _Stream, call, reply, text  # noqa: E402
from test_state import no_credits  # noqa: E402
from test_store import status_error  # noqa: E402

TEMPORAL = shutil.which("temporal")
QUEUE = "run-wf-test"
AGENTS = ["product_architect", "backend", "frontend", "data_modelling", "orchestrator"]

pytestmark = pytest.mark.skipif(TEMPORAL is None, reason="the temporal CLI is not installed")


def prd_script(agent):
    calls = [call(f"{agent}-w", "write_file", path="PRD.md", content=f"# {agent} PRD")]
    if agent == "frontend":  # the frontend agent must load a design file before it finishes
        calls.insert(0, call("fe-d", "design_md_get", name=load_library().names()[0]))
    return [reply(calls, "tool_use"), reply([text(f"{agent} done")])]


class Router:
    """A fake model client with one script per agent. A script item that is an exception is raised."""

    def __init__(self, first=None):
        self.scripts = {agent: ([first[agent]] if first and agent in first else []) + prd_script(agent) for agent in AGENTS}
        self.by_prompt = {get_agent(agent).system_prompt: agent for agent in AGENTS}
        self.requests = defaultdict(list)
        self.lock = threading.Lock()
        self.messages = NS(stream=self.stream)

    def stream(self, **kwargs):
        agent = self.by_prompt[kwargs["system"]]
        with self.lock:
            self.requests[agent].append(list(kwargs["messages"]))
            item = self.scripts[agent].pop(0)
        if isinstance(item, Exception):
            raise item
        return _Stream(item)


def run_input(tmp_path, request="A small todo app for one person."):
    return RunInput(run_dir=str(tmp_path / "run"), request=request, options=acts.ModelOptions(provider="fake"),
                    model_retry_initial_seconds=0.1)


def with_server(router, test):
    async def go():
        async with await WorkflowEnvironment.start_local(dev_server_existing_path=TEMPORAL, ip="127.0.0.1", ui=False) as env:
            async with acts.make_worker(env.client, QUEUE, acts.AgentActivities(lambda provider: router),
                                        workflows=[RunWorkflow, AgentWorkflow]):
                return await test(env)

    return asyncio.run(go())


async def wait_for(predicate, seconds=20.0):
    for _ in range(int(seconds / 0.05)):
        if await predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def status_is(handle, status):
    return (await handle.query(RunWorkflow.progress))["status"] == status


def first_message(router, agent):
    return router.requests[agent][0][0]["content"]


def test_full_flow(tmp_path):
    router = Router()

    async def test(env):
        return await env.client.execute_workflow(RunWorkflow.run, run_input(tmp_path), id="run-full", task_queue=QUEUE)

    outcome = with_server(router, test)
    assert outcome.status == "done"
    assert {a: r.status for a, r in outcome.agents.items()} == {a: "done" for a in AGENTS}
    assert outcome.agents["backend"].artifact == "artifacts/02_backend_prd/v1"
    assert outcome.agents["backend"].child_id == "run-full--backend--1"
    prds = tmp_path / "run" / "prds"
    assert (prds / "01_product_prd" / "PRD.md").read_text() == "# product_architect PRD"
    assert "# product_architect PRD" in first_message(router, "backend")  # stage 2 got the Product PRD
    orchestrator_input = first_message(router, "orchestrator")
    assert all(f"# {a} PRD" in orchestrator_input for a in ["product_architect", "backend", "frontend", "data_modelling"])
    assert "No person can answer questions" in first_message(router, "product_architect")


def test_a_failed_parallel_agent_is_retried_alone(tmp_path):
    router = Router(first={"backend": status_error(400, "messages: bad field")})

    async def test(env):
        handle = await env.client.start_workflow(RunWorkflow.run, run_input(tmp_path), id="run-retry", task_queue=QUEUE)
        await wait_for(lambda: status_is(handle, "needs_attention"))
        progress = await handle.query(RunWorkflow.progress)
        calls_before = {a: len(router.requests[a]) for a in AGENTS}
        await handle.signal(RunWorkflow.retry_agent, "backend")
        outcome = await handle.result()
        return progress, calls_before, outcome, await handle.fetch_history()

    progress, calls_before, outcome, history = with_server(router, test)
    asyncio.run(Replayer(workflows=[RunWorkflow, AgentWorkflow]).replay_workflow(history))  # deterministic
    states = {a: r["status"] for a, r in progress["agents"].items()}
    assert states == {"product_architect": "done", "backend": "failed", "frontend": "done",
                      "data_modelling": "done", "orchestrator": "pending"}
    assert "bad_request" in progress["agents"]["backend"]["summary"]["error_kind"]
    assert outcome.status == "done" and outcome.agents["backend"].attempts == 2
    assert outcome.agents["backend"].child_id == "run-retry--backend--2"
    for agent in ["product_architect", "frontend", "data_modelling"]:  # the others did not run again
        assert len(router.requests[agent]) == calls_before[agent]
    assert "reopened" in [e["kind"] for e in EventLog(tmp_path / "run").read("backend")]  # the saved state continued
    assert "# backend PRD" in first_message(router, "orchestrator")


def test_a_skipped_agent_is_reported_to_the_orchestrator(tmp_path):
    router = Router(first={"data_modelling": status_error(400, "messages: bad field")})

    async def test(env):
        handle = await env.client.start_workflow(RunWorkflow.run, run_input(tmp_path), id="run-skip", task_queue=QUEUE)
        await wait_for(lambda: status_is(handle, "needs_attention"))
        await handle.signal(RunWorkflow.skip_agent, "product_architect")  # ignored: it is done and not skippable
        await handle.signal(RunWorkflow.skip_agent, "data_modelling")
        return await handle.result()

    outcome = with_server(router, test)
    assert outcome.status == "done" and outcome.agents["data_modelling"].status == "skipped"
    task = first_message(router, "orchestrator")
    assert "continue without it: data_modelling" in task and "# data_modelling PRD" not in task


def test_resume_reaches_an_agent_that_is_out_of_credits(tmp_path):
    router = Router(first={"frontend": no_credits()})

    async def test(env):
        handle = await env.client.start_workflow(RunWorkflow.run, run_input(tmp_path), id="run-credits", task_queue=QUEUE)

        async def frontend_paused():
            return "paused" in [e["kind"] for e in EventLog(tmp_path / "run").read("frontend")]

        await wait_for(frontend_paused)
        assert await status_is(handle, "running")  # a pause is not a failure
        await handle.signal(RunWorkflow.resume)
        return await handle.result()

    outcome = with_server(router, test)
    assert outcome.status == "done" and outcome.agents["frontend"].attempts == 1


def test_stop_while_the_run_waits_for_a_choice(tmp_path):
    router = Router(first={"backend": status_error(400, "messages: bad field")})

    async def test(env):
        handle = await env.client.start_workflow(RunWorkflow.run, run_input(tmp_path), id="run-stop", task_queue=QUEUE)
        await wait_for(lambda: status_is(handle, "needs_attention"))
        await handle.signal(RunWorkflow.stop)
        return await handle.result()

    outcome = with_server(router, test)
    assert outcome.status == "stopped"
    assert outcome.agents["orchestrator"].status == "pending" and not router.requests["orchestrator"]


def test_a_bad_request_fails_the_run_at_once(tmp_path):
    router = Router()

    async def test(env):
        with pytest.raises(WorkflowFailureError):
            await env.client.execute_workflow(RunWorkflow.run, run_input(tmp_path, request="   "), id="run-bad", task_queue=QUEUE)

    with_server(router, test)
    assert not router.requests
