"""Tests for the saved agent state: JSON round trip, crash and resume, and the CLI --resume. Fake client, no cost."""

import json
from types import SimpleNamespace as NS

import anthropic
import httpx2
import pytest

from coding_agent import cli, loop
from coding_agent.agents import get_agent
from coding_agent.tools import ToolResult

from test_loop import call, make_client, reply, text


def no_credits():
    request = httpx2.Request("POST", "https://example.invalid/v1/messages")
    return anthropic.APIStatusError("Insufficient credits", response=httpx2.Response(402, request=request), body=None)


def failing_client(error, *responses):
    """A fake client that plays the responses, then raises `error` once, then plays nothing more."""
    client = make_client(*responses)
    inner = client.messages.stream

    def stream(**kwargs):
        if not client.responses:
            raise error
        return inner(**kwargs)

    client.messages = NS(stream=stream)
    return client


def coder_script():
    """A coder run with tools, a gate round and a report: 4 model turns, 3 tool calls."""
    return [
        reply([text("I write two files."),
               call("t1", "write_file", path="app/db.py", content="import sqlalchemy\n"),
               call("t2", "write_file", path="app/util.py", content="X = 1\n")], "tool_use"),
        reply([text("REPORT ONE")]),
        reply([call("t3", "write_file", path="app/db.py", content="import sqlite3\n", overwrite=True)], "tool_use"),
        reply([text("REPORT TWO")]),
    ]


def snapshot(result, workspace):
    files = {str(p.relative_to(workspace)): p.read_text() for p in sorted(workspace.rglob("*")) if p.is_file()}
    return (result.status, result.final_text, result.turns, result.files_written, result.gate_rounds, result.usage, files)


class Crash(Exception):
    pass


def test_state_round_trips_through_json(tmp_path):
    saved = []
    loop.run_agent(get_agent("coder"), "build it", tmp_path / "ws", client=make_client(*coder_script()),
                   on_state=lambda s: saved.append(json.dumps(s.to_dict())))
    assert len(saved) == 4 + 3 + 2  # one save per step: model turns, tool calls, checks
    for text_ in saved:
        state = loop.AgentState.from_dict(json.loads(text_))
        assert json.dumps(state.to_dict()) == text_
    final = loop.AgentState.from_dict(json.loads(saved[-1]))
    assert final.status == "done" and final.phase == "finished" and final.turn == 4


def test_unknown_state_version_and_fields_are_refused():
    data = loop.new_state(get_agent("backend"), "x").to_dict()
    with pytest.raises(ValueError):
        loop.AgentState.from_dict({**data, "version": 99})
    with pytest.raises(ValueError):
        loop.AgentState.from_dict({**data, "surprise": 1})


@pytest.mark.parametrize("crash_after", range(1, 9))
def test_crash_after_any_step_resumes_to_the_same_result(tmp_path, crash_after):
    spec = get_agent("coder")
    expected = snapshot(loop.run_agent(spec, "build it", tmp_path / "a", client=make_client(*coder_script())), tmp_path / "a")

    state_file = tmp_path / "state.json"
    client = make_client(*coder_script())
    steps = []

    def save_then_crash(state):
        loop.save_state(state_file, state)
        steps.append(state.phase)
        if len(steps) == crash_after:
            raise Crash

    with pytest.raises(Crash):
        loop.run_agent(spec, "build it", tmp_path / "b", client=client, on_state=save_then_crash)

    resumed = loop.run_agent(spec, "", tmp_path / "b", client=client, state=loop.load_state(state_file))
    assert snapshot(resumed, tmp_path / "b") == expected
    assert not client.responses  # every model turn was paid for once


def test_out_of_credits_stops_and_resumes_without_repeating_work(tmp_path):
    spec = get_agent("backend")
    saved = {}
    first = failing_client(no_credits(), reply([call("a", "write_file", path="prd.md", content="v1")], "tool_use"))
    result = loop.run_agent(spec, "write the PRD", tmp_path, client=first, on_state=lambda s: saved.update(state=s.to_dict()))
    assert result.status == "api_error" and "402" in result.error and result.turns == 1
    state = loop.AgentState.from_dict(saved["state"])
    assert loop.can_resume(state) and state.phase == "model"

    (tmp_path / "prd.md").write_text("changed by hand")  # the tool call must not run again
    second = make_client(reply([text("PRD done")]))
    events = []
    result = loop.run_agent(spec, "", tmp_path, client=second, state=state, on_event=lambda k, d: events.append((k, d)))
    assert result.status == "done" and result.turns == 2 and result.files_written == ["prd.md"]
    assert (tmp_path / "prd.md").read_text() == "changed by hand"
    assert result.usage["input_tokens"] == 20  # the usage of the first part is kept
    sent = second.requests[0]["messages"]
    assert sent[0]["content"] == "write the PRD" and sent[-1]["content"][0]["tool_use_id"] == "a"
    assert events[0] == ("start", {"agent": "backend", "model": loop.DEFAULT_MODEL, "workspace": str(tmp_path.resolve()),
                                   "resumed": True, "turn": 1})


def test_a_finished_run_cannot_resume(tmp_path):
    saved = {}
    loop.run_agent(get_agent("backend"), "x", tmp_path, client=make_client(reply([text("done")])),
                   on_state=lambda s: saved.update(state=s.to_dict()))
    state = loop.AgentState.from_dict(saved["state"])
    assert not loop.can_resume(state)
    with pytest.raises(ValueError):
        loop.run_agent(get_agent("backend"), "", tmp_path, client=make_client(), state=state)
    with pytest.raises(ValueError):
        loop.run_agent(get_agent("coder"), "", tmp_path, client=make_client(), state=loop.new_state(get_agent("backend"), "x"))


def test_tool_results_must_come_in_order():
    state = loop.new_state(get_agent("backend"), "x")
    loop.apply_turn(state, loop.Turn("tool_use", [
        {"type": "tool_use", "id": "a", "name": "read_file", "input": {"path": "."}},
        {"type": "tool_use", "id": "b", "name": "read_file", "input": {"path": "."}},
    ], {"input_tokens": 1}))
    assert loop.next_action(state, 10) == "run_tool" and len(state.pending_calls) == 2
    with pytest.raises(ValueError):
        loop.apply_tool_result(state, {"id": "b", "name": "read_file", "input": {}}, ToolResult("x"), 0)
    loop.apply_tool_result(state, state.pending_calls[0], ToolResult("x"), 0)
    assert state.phase == "tools" and len(state.tool_results) == 1
    loop.apply_tool_result(state, state.pending_calls[0], ToolResult("y", is_error=True), 0)
    assert state.phase == "model" and state.called == ["read_file"]
    assert [b["tool_use_id"] for b in state.messages[-1]["content"]] == ["a", "b"]


def test_cli_saves_state_and_resumes(tmp_path, monkeypatch, capsys):
    clients = [failing_client(no_credits()), make_client(reply([text("PRD done")]))]
    monkeypatch.setattr(cli.providers, "make_client", lambda provider, env_file: clients.pop(0))
    state_file = tmp_path / "s.json"
    common = ["--agent", "backend", "--workspace", str(tmp_path / "ws"), "--log-dir", str(tmp_path / "logs"),
              "--state-file", str(state_file)]
    assert cli.main([*common, "--task", "Write the PRD."]) == 1
    out = capsys.readouterr().out
    assert "--resume" in out and state_file.is_file()
    assert cli.main([*common, "--resume"]) == 0
    assert "resumed after turn 0" in capsys.readouterr().out
    assert loop.load_state(state_file).status == "done"
    assert cli.main([*common, "--resume"]) == 2  # a finished run does not continue
