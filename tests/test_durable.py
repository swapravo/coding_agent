"""Phase 0 check: a hello-world workflow on a short-lived local Temporal dev server.

The test uses the `temporal` CLI that is installed on this computer (it downloads nothing).
It is skipped when the CLI is not on PATH.
"""

import asyncio
import shutil

import pytest

pytest.importorskip("temporalio")

from temporalio.testing import WorkflowEnvironment  # noqa: E402

from coding_agent.durable.hello import run_hello  # noqa: E402

TEMPORAL = shutil.which("temporal")


@pytest.mark.skipif(TEMPORAL is None, reason="the temporal CLI is not installed")
def test_hello_workflow_runs_on_a_local_dev_server():
    async def go():
        async with await WorkflowEnvironment.start_local(dev_server_existing_path=TEMPORAL, ip="127.0.0.1", ui=False) as env:
            return await run_hello(env.client, "test")

    assert asyncio.run(go()) == "Hello, test. The worker ran this activity."


# ---- phase 3: the agent activities on a real (short-lived) server ------------------------------

from datetime import timedelta  # noqa: E402

from temporalio import workflow  # noqa: E402
from temporalio.common import RetryPolicy  # noqa: E402
from temporalio.exceptions import ActivityError, ApplicationError  # noqa: E402
from temporalio.worker import UnsandboxedWorkflowRunner  # noqa: E402

from coding_agent.durable import activities as acts  # noqa: E402
from coding_agent.durable.events import EventLog  # noqa: E402

from test_loop import call, make_client, reply, text  # noqa: E402
from test_state import no_credits  # noqa: E402
from test_store import status_error  # noqa: E402

FAST_RETRY = RetryPolicy(initial_interval=timedelta(milliseconds=100), non_retryable_error_types=acts.NON_RETRYABLE)


@workflow.defn(sandboxed=False)
class OneAgentTestWorkflow:
    """A minimal agent loop over the activities. The real AgentWorkflow is phase 4."""

    @workflow.run
    async def run(self, start: acts.StartAgentInput) -> str:
        options = {k: v for k, v in acts.ACTIVITY_OPTIONS["model_turn"].items() if k != "retry_policy"}
        summary = await workflow.execute_activity_method(acts.AgentActivities.start_agent, start, **acts.ACTIVITY_OPTIONS["start_agent"])
        try:
            while summary.status == "running":
                ref = acts.AgentRef(start.run_dir, start.agent, start.workspace, summary.state_key)
                if summary.phase == "model":
                    inp = acts.ModelTurnInput(ref, acts.ModelOptions(provider="fake"), summary.spec_hash)
                    summary = await workflow.execute_activity_method(acts.AgentActivities.model_turn, inp,
                                                                     retry_policy=FAST_RETRY, **options)
                elif summary.phase == "tools":
                    summary = await workflow.execute_activity_method(acts.AgentActivities.run_tool, ref, **acts.ACTIVITY_OPTIONS["run_tool"])
                else:
                    summary = await workflow.execute_activity_method(acts.AgentActivities.run_checks, ref, **acts.ACTIVITY_OPTIONS["run_checks"])
        except ActivityError as error:
            cause = error.cause
            return f"error:{cause.type}" if isinstance(cause, ApplicationError) else f"error:{cause}"
        return f"{summary.status}:{summary.turn}:{','.join(summary.files_written)}"


def raising_once(error, *responses):
    """A fake client: the first call raises `error`, the next calls play the responses."""
    client = make_client(*responses)
    inner, raised = client.messages.stream, []

    def stream(**kwargs):
        if not raised:
            raised.append(1)
            raise error
        return inner(**kwargs)

    client.messages = type(client.messages)(stream=stream)
    return client


@pytest.mark.skipif(TEMPORAL is None, reason="the temporal CLI is not installed")
def test_agent_activities_on_a_local_dev_server(tmp_path):
    clients = {}
    worker_acts = acts.AgentActivities(lambda provider: clients["now"])

    def start(name):
        return acts.StartAgentInput(run_dir=str(tmp_path / name), agent="backend", workspace=str(tmp_path / name / "ws"),
                                    task="Write the PRD.")

    async def go():
        async with await WorkflowEnvironment.start_local(dev_server_existing_path=TEMPORAL, ip="127.0.0.1", ui=False) as env:
            async with acts.make_worker(env.client, "agents-test", worker_acts, workflows=[OneAgentTestWorkflow],
                                        workflow_runner=UnsandboxedWorkflowRunner()):
                results = []
                # 1. A rate limit first: Temporal retries the model turn, then the agent finishes.
                clients["now"] = raising_once(status_error(429),
                                              reply([call("a", "write_file", path="PRD.md", content="# PRD")], "tool_use"),
                                              reply([text("done")]))
                results.append(await env.client.execute_workflow(OneAgentTestWorkflow.run, start("ok"), id="agent-ok",
                                                                 task_queue="agents-test"))
                # 2. No credits: not retried; the workflow sees the typed error.
                clients["now"] = raising_once(no_credits(), reply([text("never")]))
                results.append(await env.client.execute_workflow(OneAgentTestWorkflow.run, start("broke"), id="agent-broke",
                                                                 task_queue="agents-test"))
                return results

    ok, broke = asyncio.run(go())
    assert ok == "done:2:PRD.md"
    assert (tmp_path / "ok" / "ws" / "PRD.md").read_text() == "# PRD"
    kinds = [e["kind"] for e in EventLog(tmp_path / "ok").read("backend")]
    assert kinds.count("api_error") == 1 and "retry" in kinds and kinds[-1] == "done"
    assert broke == "error:out_of_credits"
