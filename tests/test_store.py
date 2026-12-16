"""Tests for phase 2: the run store, the tool ledger, and typed model errors. Fake client, no cost."""

import json
import shutil

import anthropic
import httpx2
import pytest

from coding_agent import loop, pipeline
from coding_agent.agents import get_agent
from coding_agent.store import RunStore, StoreError, ToolLedger
from coding_agent.tools import ToolResult

from test_loop import call, make_client, reply, text
from test_state import failing_client, no_credits


def status_error(code, message="boom"):
    request = httpx2.Request("POST", "https://example.invalid/v1/messages")
    return anthropic.APIStatusError(message, response=httpx2.Response(code, request=request), body=None)


@pytest.mark.parametrize("error, kind, retryable", [
    (status_error(402), "out_of_credits", False),
    (status_error(400, "Your credit balance is too low to access the API."), "out_of_credits", False),
    (status_error(429), "rate_limited", True),
    (status_error(529), "unavailable", True),
    (status_error(500), "unavailable", True),
    (status_error(401), "auth_failed", False),
    (status_error(400, "messages: bad field"), "bad_request", False),
    (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://example.invalid")), "unavailable", True),
])
def test_api_errors_are_typed(error, kind, retryable):
    typed = loop.classify_api_error(error)
    assert typed.kind == kind and typed.retryable is retryable


def test_out_of_credits_is_reported_with_its_kind(tmp_path):
    events = []
    result = loop.run_agent(get_agent("backend"), "x", tmp_path, client=failing_client(no_credits()),
                            on_event=lambda k, d: events.append((k, d)))
    assert result.status == "api_error" and result.error_kind == "out_of_credits"
    assert events[-1][0] == "done" and events[-1][1]["error_kind"] == "out_of_credits"


def test_states_are_versioned_and_never_overwritten(tmp_path):
    store = RunStore(tmp_path)
    state = loop.new_state(get_agent("backend"), "x")
    first = store.put_state("backend", state)
    state.turn = 1
    second = store.put_state("backend", state)
    assert first != second and store.state_keys("backend") == [first, second]
    assert store.get_state(first).turn == 0 and store.get_state(second).turn == 1
    assert store.latest_state_key("backend") == second and store.latest_state_key("qa") is None


def test_a_damaged_or_foreign_key_is_refused(tmp_path):
    store = RunStore(tmp_path)
    key = store.put_state("backend", loop.new_state(get_agent("backend"), "x"))
    (tmp_path / key).write_text((tmp_path / key).read_text().replace('"turn": 0', '"turn": 7'))
    with pytest.raises(StoreError):
        store.get_state(key)
    for bad in ["../x.json", "states/../../etc/000001-0123456789abcdef.json", "artifacts/x"]:
        with pytest.raises(StoreError):
            store.get_state(bad)
    with pytest.raises(StoreError):
        store.put_state("../evil", loop.new_state(get_agent("backend"), "x"))


def test_artifacts_get_a_new_version_each_time(tmp_path):
    store = RunStore(tmp_path)
    v1 = store.put_artifact("01_product", {"PRD.md": "one", "parts/a.md": "A"})
    v2 = store.put_artifact("01_product", {"PRD.md": "two"})
    assert (v1, v2) == ("artifacts/01_product/v1", "artifacts/01_product/v2")
    assert store.get_artifact(v1) == {"PRD.md": "one", "parts/a.md": "A"} and store.get_artifact(v2) == {"PRD.md": "two"}
    with pytest.raises(StoreError):
        store.put_artifact("x", {"../../escape.md": "no"})
    assert not (tmp_path / "escape.md").exists()


def test_ledger_returns_the_stored_result(tmp_path):
    ledger = ToolLedger(tmp_path)
    assert ledger.get("0001-00-toolu_1") is None
    ledger.put("0001-00-toolu_1", ToolResult("added", is_error=False))
    assert ledger.get("0001-00-toolu_1") == ToolResult("added", is_error=False)
    ledger.put("odd id/../x", ToolResult("ok"))  # an unsafe id is stored under its hash
    assert ledger.get("odd id/../x") == ToolResult("ok") and not (tmp_path.parent / "x.json").exists()


def coder_with_new_file():
    return [
        reply([call("t1", "write_file", path="app/main.py", content="def main():\n    return 1\n"),
               call("t2", "add_symbol", path="app/main.py", source="def extra():\n    return 2\n")], "tool_use"),
        reply([text("REPORT")]),
    ]


@pytest.mark.parametrize("crash_at_save", [2, 3])  # during the write_file step, during the add_symbol step
def test_crash_inside_a_tool_step_does_not_repeat_the_change(tmp_path, crash_at_save):
    """The tool ran, but the process died before the state was saved. The step runs again on resume."""
    spec = get_agent("coder")
    clean = tmp_path / "clean"
    expected = loop.run_agent(spec, "build", clean, client=make_client(*coder_with_new_file()))
    expected_code = (clean / "app" / "main.py").read_text()
    assert expected.status == "done" and expected_code.count("def extra") == 1

    store = RunStore(tmp_path / "store")
    client = make_client(*coder_with_new_file())
    saves = []

    class Crash(Exception):
        pass

    def crash_before_save(state):
        saves.append(1)
        if len(saves) == crash_at_save:
            raise Crash  # the step's tool already ran
        store.put_state("coder", state)

    ws = tmp_path / "ws"
    with pytest.raises(Crash):
        loop.run_agent(spec, "build", ws, client=client, on_state=crash_before_save, ledger=store.ledger("coder"))
    state = store.get_state(store.latest_state_key("coder"))
    assert state.phase == "tools"  # the crash was in the middle of the tool calls
    result = loop.run_agent(spec, "", ws, client=client, state=state, ledger=store.ledger("coder"))
    assert result.status == "done" and result.files_written == expected.files_written
    assert (ws / "app" / "main.py").read_text() == expected_code  # one copy of each change
    assert not any(b.get("is_error") for m in client.requests[-1]["messages"] if isinstance(m["content"], list)
                   for b in m["content"] if b.get("type") == "tool_result")


def test_without_a_ledger_the_repeated_step_fails(tmp_path):
    """Shows why the ledger is needed: write_file without overwrite fails the second time."""
    spec = get_agent("coder")
    state = loop.new_state(spec, "x")
    loop.apply_turn(state, loop.Turn("tool_use", [{"type": "tool_use", "id": "t1", "name": "write_file",
                                                    "input": {"path": "a.py", "content": "x = 1\n"}}], {}))
    schemas = loop.tool_schemas(spec)
    from coding_agent.tools.paths import use_workspace
    with use_workspace(tmp_path):
        assert not loop.run_tool_once(spec, state, state.pending_calls[0], schemas, None).is_error
        assert loop.run_tool_once(spec, state, state.pending_calls[0], schemas, None).is_error
        ledger = ToolLedger(tmp_path / ".ledger")
        first = loop.run_tool_once(spec, state, state.pending_calls[0], schemas, ledger)
        again = loop.run_tool_once(spec, state, state.pending_calls[0], schemas, ledger)
        assert first == again


def test_pipeline_saves_every_agent_state(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "STAGES", [["product_architect"], ["backend"]])  # one agent at a time: the fake client is shared
    client = make_client(*[reply([call("w", "write_file", path="PRD.md", content="# PRD")], "tool_use"),
                           reply([text("done")])] * 2)
    status = pipeline.run_pipeline("A todo app.", tmp_path, client=client, model="m", compat=True, include_coder=False,
                                   emit=lambda e: None, cancel=__import__("threading").Event())
    assert status == "done"
    store = RunStore(tmp_path / "store")
    for agent in ("product_architect", "backend"):
        keys = store.state_keys(agent)
        assert keys, agent
        assert len(keys) == 4 and store.get_state(keys[-1]).status == "done"  # model turn, tool call, model turn, checks
        assert store.ledger(agent).get("0001-00-w") is not None  # the write was recorded
