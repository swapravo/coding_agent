"""Phase 3: each Temporal activity, run alone in Temporal's ActivityEnvironment. Fake model client, no cost, no server."""

import dataclasses
import time
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("temporalio")

from temporalio.exceptions import ApplicationError  # noqa: E402
from temporalio.testing import ActivityEnvironment  # noqa: E402

from coding_agent.agents import get_agent  # noqa: E402
from coding_agent.durable import activities as acts  # noqa: E402
from coding_agent.durable.events import EventLog  # noqa: E402
from coding_agent.store import RunStore  # noqa: E402

from test_loop import call, make_client, reply, text  # noqa: E402
from test_state import failing_client, no_credits  # noqa: E402
from test_store import status_error  # noqa: E402


@pytest.fixture
def env():
    environment = ActivityEnvironment()
    environment.beats = []
    environment.on_heartbeat = lambda *details: environment.beats.append(details)
    return environment


def start(env, tmp_path, agent="backend", task="Write the PRD.", prds=()):
    worker = acts.AgentActivities({})
    inp = acts.StartAgentInput(run_dir=str(tmp_path / "run"), agent=agent, workspace=str(tmp_path / "ws"),
                               task=task, prd_paths=list(prds))
    return env.run(worker.start_agent, inp)


def ref_of(tmp_path, summary, agent="backend"):
    return acts.AgentRef(run_dir=str(tmp_path / "run"), agent=agent, workspace=str(tmp_path / "ws"), state_key=summary.state_key)


def turn_input(tmp_path, summary, agent="backend"):
    return acts.ModelTurnInput(ref=ref_of(tmp_path, summary, agent), options=acts.ModelOptions(provider="fake", compat=True),
                               spec_hash=summary.spec_hash)


def events(tmp_path, agent="backend"):
    return [e["kind"] for e in EventLog(tmp_path / "run").read(agent)]


def test_start_agent_saves_the_first_state(env, tmp_path):
    summary = start(env, tmp_path)
    assert (summary.phase, summary.status, summary.turn) == ("model", "running", 0)
    assert summary.spec_hash == acts.spec_hash(get_agent("backend"))
    state = RunStore(tmp_path / "run").get_state(summary.state_key)
    assert state.messages[0]["content"].startswith("Write the PRD.")
    assert events(tmp_path) == ["start"] and (tmp_path / "ws").is_dir()


@pytest.mark.parametrize("agent, prds, kind", [("nope", [], "config_error"), ("backend", ["/missing/prd.md"], "prd_error")])
def test_start_agent_errors_are_not_retried(env, tmp_path, agent, prds, kind):
    with pytest.raises(ApplicationError) as caught:
        start(env, tmp_path, agent=agent, prds=prds)
    assert caught.value.type == kind and caught.value.non_retryable


def test_model_turn_streams_to_the_log_and_saves_a_new_state(env, tmp_path):
    summary = start(env, tmp_path)
    response = reply([text("I write it."), call("a", "write_file", path="PRD.md", content="# PRD")], "tool_use")
    client = make_client(response)
    client.messages.stream = (lambda inner: lambda **kw: _with_events(inner(**kw)))(client.messages.stream)
    after = env.run(acts.AgentActivities({"fake": client}).model_turn, turn_input(tmp_path, summary))
    assert (after.phase, after.turn, after.pending_calls) == ("tools", 1, 1)
    assert after.state_key != summary.state_key and after.usage["input_tokens"] == 10
    assert RunStore(tmp_path / "run").get_state(summary.state_key).turn == 0  # the old state is not changed
    assert events(tmp_path) == ["start", "delta", "turn", "plan"]
    assert env.beats  # a heartbeat for the streamed text
    assert "eager_input_streaming" not in client.requests[0]["tools"][0]  # compat option reached the call


def _with_events(stream):
    stream.events = [NS(type="text", text="I write it.")]
    return stream


@pytest.mark.parametrize("error, kind, non_retryable", [
    (no_credits(), "out_of_credits", True),
    (status_error(429), "rate_limited", False),
    (status_error(503), "unavailable", False),
    (status_error(400, "bad field"), "bad_request", True),
])
def test_model_errors_become_typed_application_errors(env, tmp_path, error, kind, non_retryable):
    summary = start(env, tmp_path)
    with pytest.raises(ApplicationError) as caught:
        env.run(acts.AgentActivities({"fake": failing_client(error)}).model_turn, turn_input(tmp_path, summary))
    assert caught.value.type == kind and caught.value.non_retryable is non_retryable
    assert RunStore(tmp_path / "run").state_keys("backend") == [summary.state_key]  # no new state after a failure
    assert events(tmp_path)[-1] == "api_error"


def test_a_changed_prompt_is_refused(env, tmp_path):
    summary = start(env, tmp_path)
    inp = turn_input(tmp_path, dataclasses.replace(summary, spec_hash="0" * 16))
    with pytest.raises(ApplicationError) as caught:
        env.run(acts.AgentActivities({"fake": make_client()}).model_turn, inp)
    assert caught.value.type == "prompt_changed" and caught.value.non_retryable


def test_a_step_on_the_wrong_state_is_refused(env, tmp_path):
    summary = start(env, tmp_path)
    with pytest.raises(ApplicationError) as caught:
        env.run(acts.AgentActivities({}).run_tool, ref_of(tmp_path, summary))
    assert caught.value.type == "wrong_step"
    with pytest.raises(ApplicationError) as caught:
        env.run(acts.AgentActivities({}).run_tool, dataclasses.replace(ref_of(tmp_path, summary), state_key="states/backend/x"))
    assert caught.value.type == "store_error"


def test_unknown_provider_is_a_config_error(env, tmp_path):
    summary = start(env, tmp_path)
    with pytest.raises(ApplicationError) as caught:
        env.run(acts.AgentActivities({}).model_turn, turn_input(tmp_path, summary))
    assert caught.value.type == "config_error"


def tool_state(env, tmp_path):
    summary = start(env, tmp_path)
    client = make_client(reply([call("a", "write_file", path="PRD.md", content="# PRD")], "tool_use"))
    return env.run(acts.AgentActivities({"fake": client}).model_turn, turn_input(tmp_path, summary))


def test_run_tool_and_its_retry_change_the_file_once(env, tmp_path):
    before = tool_state(env, tmp_path)
    worker = acts.AgentActivities({})
    first = env.run(worker.run_tool, ref_of(tmp_path, before))
    assert (first.phase, first.files_written) == ("model", ["PRD.md"])
    assert (tmp_path / "ws" / "PRD.md").read_text() == "# PRD"
    (tmp_path / "ws" / "PRD.md").write_text("edited later")
    # The completion of the first attempt was lost: Temporal runs the activity again with the same input.
    env.info = dataclasses.replace(env.info, attempt=2)
    again = env.run(worker.run_tool, ref_of(tmp_path, before))
    assert (tmp_path / "ws" / "PRD.md").read_text() == "edited later"  # not written twice
    result = RunStore(tmp_path / "run").get_state(again.state_key).messages[-1]["content"][0]
    assert result["tool_use_id"] == "a" and not result.get("is_error")
    assert events(tmp_path)[-4:] == ["retry", "act", "observe", "tool"]


def test_run_checks_sends_gate_problems_back_then_finishes(env, tmp_path):
    summary = start(env, tmp_path, agent="coder", task="Build it.")
    client = make_client(
        reply([call("a", "write_file", path="app/db.py", content="import sqlalchemy\n")], "tool_use"),
        reply([text("REPORT ONE")]),
        reply([call("b", "write_file", path="app/db.py", content="import sqlite3\n", overwrite=True)], "tool_use"),
        reply([text("REPORT TWO")]),
    )
    worker = acts.AgentActivities({"fake": client})
    kinds = []
    while summary.status == "running":
        ref = ref_of(tmp_path, summary, "coder")
        if summary.phase == "model":
            summary = env.run(worker.model_turn, turn_input(tmp_path, summary, "coder"))
        elif summary.phase == "tools":
            summary = env.run(worker.run_tool, ref)
        else:
            summary = env.run(worker.run_checks, ref)
        kinds.append(summary.phase)
    assert summary.status == "done" and summary.gate_rounds == 1 and summary.turn == 4
    assert (tmp_path / "ws" / "BUILD_REPORT.md").read_text() == "REPORT TWO\n"
    assert "gate" in events(tmp_path, "coder") and events(tmp_path, "coder")[-1] == "done"


def test_finish_agent_keeps_a_resumable_phase(env, tmp_path):
    summary = start(env, tmp_path)
    worker = acts.AgentActivities({})
    done = env.run(worker.finish_agent, acts.FinishInput(ref=ref_of(tmp_path, summary), status="max_turns", error="limit"))
    assert (done.status, done.phase, done.error) == ("max_turns", "model", "limit")
    with pytest.raises(ApplicationError):
        env.run(worker.finish_agent, acts.FinishInput(ref=ref_of(tmp_path, summary), status="done", error=""))


def test_save_artifact_and_emit_event(env, tmp_path):
    (tmp_path / "ws" / "parts").mkdir(parents=True)
    (tmp_path / "ws" / "PRD.md").write_text("one")
    (tmp_path / "ws" / "parts" / "a.md").write_text("A")
    worker = acts.AgentActivities({})
    inp = acts.ArtifactInput(run_dir=str(tmp_path / "run"), name="02_backend", workspace=str(tmp_path / "ws"),
                             paths=["PRD.md", "parts/a.md"])
    assert env.run(worker.save_artifact, inp) == "artifacts/02_backend/v1"
    assert env.run(worker.save_artifact, inp) == "artifacts/02_backend/v2"
    assert RunStore(tmp_path / "run").get_artifact("artifacts/02_backend/v2") == {"PRD.md": "one", "parts/a.md": "A"}
    with pytest.raises(ApplicationError):
        env.run(worker.save_artifact, dataclasses.replace(inp, paths=["../outside.md"]))
    env.run(worker.emit_event, acts.EventInput(run_dir=str(tmp_path / "run"), agent="backend", kind="stage", data={"status": "running"}))
    assert EventLog(tmp_path / "run").read("backend")[-1]["status"] == "running"


def test_heartbeating_beats_while_the_block_runs(env):
    def slow():
        with acts.heartbeating(every=0.02):
            time.sleep(0.15)

    env.run(slow)
    assert len(env.beats) >= 3
