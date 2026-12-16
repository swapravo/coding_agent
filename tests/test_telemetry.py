"""OpenTelemetry spans for Langfuse (docs/OBSERVABILITY_PLAN.md), caught in memory. No Langfuse, no cost."""

import dataclasses
import json
import time
from types import SimpleNamespace as NS

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from coding_agent import loop, metrics, telemetry
from coding_agent.agents import get_agent

from test_loop import _Stream, call, make_client, reply, text
from test_state import failing_client, no_credits


@pytest.fixture
def spans():
    exporter = InMemorySpanExporter()
    assert telemetry.setup("test", exporter=exporter)
    yield exporter
    telemetry.shutdown()


def attrs(span):
    return dict(span.attributes)


def meta(span, key):
    return span.attributes.get(f"langfuse.observation.metadata.{key}")


def named(exporter, name):
    return [s for s in exporter.get_finished_spans() if s.name == name]


def streaming(client):
    """Every response of the fake client streams one piece of text first (for the time to the first token)."""
    inner = client.messages.stream

    def stream(**kwargs):
        result = inner(**kwargs)
        result.events = [NS(type="text", text="...")]
        return result

    client.messages.stream = stream
    return client


# ---- setup -------------------------------------------------------------------------------------


def test_setup_is_off_without_langfuse_keys(monkeypatch, tmp_path):
    for name in telemetry.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    assert telemetry.setup("x", env_file=tmp_path / "missing.env") is False
    assert not telemetry.enabled()
    loop.run_agent(get_agent("backend"), "x", tmp_path, client=make_client(reply([text("done")])))  # works without spans


def test_load_config_reads_only_the_three_names(monkeypatch, tmp_path):
    for name in telemetry.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    env = tmp_path / ".env"
    env.write_text("LANGFUSE_HOST=http://localhost:3000/\nLANGFUSE_PUBLIC_KEY=pk-lf-1\nLANGFUSE_SECRET_KEY=sk-lf-2\nOTHER=x\n")
    config = telemetry.load_config(env)
    assert (config.host, config.public_key, config.secret_key) == ("http://localhost:3000", "pk-lf-1", "sk-lf-2")
    assert telemetry.trace_url(config, "run-a").startswith("http://localhost:3000/project/coding-agent/traces/")


# ---- metrics 1, 2, 3, 4, 6, 8: one agent with the loop -----------------------------------------


def test_run_agent_traces_model_calls_tools_and_the_agent(spans, tmp_path):
    priced = reply([call("r2", "read_file", path="notes.md")], "tool_use")
    priced.usage = NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=50, cache_creation_input_tokens=0,
                      cost=0.0021)
    client = streaming(make_client(
        reply([call("w", "write_file", path="notes.md", content="x"), call("e", "read_file", path=".env")], "tool_use"),
        priced,
        reply([call("r3", "read_file", path="notes.md")], "tool_use"),
        reply([text("part")], "max_tokens"),
        reply([text("done")]),
    ))
    scope = telemetry.Scope(run_id="run-1", agent="backend", model="m", provider="openrouter", engine="local")
    result = loop.run_agent(get_agent("backend"), "go", tmp_path, client=client, model="m", trace=scope)
    assert result.status == "done"

    agent = named(spans, "agent backend")[0]
    generations = named(spans, "model_turn")
    assert len(generations) == 5
    assert all(g.parent.span_id == agent.context.span_id for g in generations)
    first = attrs(generations[0])
    assert first["langfuse.observation.type"] == "generation" and first["langfuse.observation.model.name"] == "m"
    assert json.loads(first["langfuse.observation.usage_details"])["input"] == 10
    assert "langfuse.observation.completion_start_time" in first and meta(generations[0], "ttft_ms") >= 0
    assert meta(generations[0], "agent") == "backend" and meta(generations[0], "provider") == "openrouter"
    assert json.loads(attrs(generations[1])["langfuse.observation.cost_details"]) == {"total": 0.0021}
    assert meta(generations[1], "cost_source") == "provider" and meta(generations[1], "context_tokens") == 150
    assert attrs(generations[3])["langfuse.observation.level"] == "WARNING" and meta(generations[3], "max_tokens_cut")

    tools = [s for s in spans.get_finished_spans() if s.name.startswith("tool ")]
    assert [(meta(t, "tool"), meta(t, "outcome"), meta(t, "repeated")) for t in tools] == [
        ("write_file", "ok", 0), ("read_file", "blocked", 0), ("read_file", "ok", 0), ("read_file", "ok", 1)]
    assert attrs(tools[1])["langfuse.observation.level"] == "WARNING"
    assert all(t.parent.span_id == agent.context.span_id for t in tools)

    assert meta(agent, "turns") == 5 and meta(agent, "max_tokens_cuts") == 1 and meta(agent, "agent_status") == "done"
    assert json.loads(meta(agent, "stop_reasons")) == {"tool_use": 3, "max_tokens": 1, "end_turn": 1}
    assert all(s.attributes["langfuse.session.id"] == "run-1" for s in spans.get_finished_spans())


def test_a_failed_model_call_is_an_error_generation(spans, tmp_path):
    client = failing_client(no_credits())
    result = loop.run_agent(get_agent("backend"), "go", tmp_path, client=client)
    assert result.error_kind == "out_of_credits"
    generation = named(spans, "model_turn")[0]
    assert attrs(generation)["langfuse.observation.level"] == "ERROR"
    assert meta(generation, "error_kind") == "out_of_credits" and meta(generation, "status_code") == 402
    assert meta(named(spans, "agent backend")[0], "agent_status") == "api_error"


def test_price_list_cost_and_context_share(spans, tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "catalog", telemetry.Catalog({"m": telemetry.ModelInfo(
        prompt=1e-6, completion=2e-6, cache_read=1e-7, context_length=1000)}))
    scope = telemetry.Scope(run_id="r", agent="backend", model="m", provider="openrouter")
    loop.run_agent(get_agent("backend"), "go", tmp_path, client=make_client(reply([text("done")])), model="m", trace=scope)
    generation = named(spans, "model_turn")[0]
    cost = json.loads(attrs(generation)["langfuse.observation.cost_details"])
    assert cost["total"] == pytest.approx(10 * 1e-6 + 5 * 2e-6)
    assert meta(generation, "cost_source") == "price_list" and meta(generation, "context_used") == 0.01


# ---- metric 9 and the fixed ids: spans from the event log --------------------------------------


def write_events(run_dir, agent, rows):
    folder = run_dir / "events"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{agent}.jsonl").open("a") as handle:
        for row in rows:
            handle.write(json.dumps({"agent": agent, **row}) + "\n")


def test_agent_and_run_spans_from_the_event_log(spans, tmp_path):
    run_dir, t = tmp_path / "abc123", time.time() - 100
    write_events(run_dir, "backend", [
        {"kind": "stage", "status": "running", "attempt": 1, "child": "run-abc--backend--1", "t": t},
        {"kind": "turn", "stop_reason": "tool_use", "t": t + 1},
        {"kind": "done", "status": "api_error", "error_kind": "bad_request", "turns": 1, "usage": {}, "t": t + 2},
        {"kind": "stage", "status": "failed", "error": "bad", "t": t + 3},
        {"kind": "stage", "status": "running", "attempt": 2, "child": "run-abc--backend--2", "t": t + 40},
        {"kind": "paused", "reason": "out_of_credits", "t": t + 50},
        {"kind": "resumed", "t": t + 60},
        {"kind": "turn", "stop_reason": "end_turn", "t": t + 61},
        {"kind": "done", "status": "done", "turns": 2, "usage": {"input_tokens": 7}, "t": t + 62},
        {"kind": "stage", "status": "done", "t": t + 63},
    ])
    write_events(run_dir, "run", [{"kind": "needs_attention", "failed": ["backend"], "t": t + 10},
                                  {"kind": "run_done", "status": "done", "t": t + 64}])

    telemetry.agent_attempt_span(run_dir, "run-abc", "backend", "done", None)
    telemetry.run_span(run_dir, "run-abc", "done")

    agent, run = named(spans, "agent backend")[0], named(spans, "run")[0]
    assert agent.context.span_id == telemetry.agent_span_id("run-abc--backend--2")  # the last attempt
    assert agent.context.trace_id == run.context.trace_id == telemetry.trace_id_for("run-abc")
    assert agent.parent.span_id == run.context.span_id == telemetry.run_span_id("run-abc") and run.parent is None
    assert meta(agent, "attempt") == 2 and meta(agent, "turns_this_attempt") == 1 and meta(agent, "agent_status") == "done"
    assert (agent.end_time - agent.start_time) / 1e9 > 60
    assert meta(run, "waiting_for_person_s") == pytest.approx(30, abs=0.2)  # needs_attention -> attempt 2
    assert meta(run, "paused_s") == pytest.approx(10, abs=0.2)
    assert meta(run, "needs_attention") == 1 and json.loads(meta(run, "agents")) == {"backend": "done"}
    assert run.attributes["langfuse.session.id"] == "abc123"
    assert [s.name for s in spans.get_finished_spans()].count("waiting for a person") == 1


# ---- the durable engine: every step finds its parent from the workflow ids ---------------------


def test_activity_spans_go_under_the_agent_attempt(spans, tmp_path):
    pytest.importorskip("temporalio")
    from temporalio.testing import ActivityEnvironment

    from coding_agent.durable import activities as acts
    from test_activities import start, turn_input

    env = ActivityEnvironment()
    summary = start(env, tmp_path)
    env.info = dataclasses.replace(env.info, workflow_id="run-xyz--backend--3", attempt=2)
    client = make_client(reply([call("a", "read_file", path=".")], "tool_use"))
    after = env.run(acts.AgentActivities({"fake": client}).model_turn, turn_input(tmp_path, summary))
    env.run(acts.AgentActivities({}).run_tool, acts.AgentRef(str(tmp_path / "run"), "backend", str(tmp_path / "ws"),
                                                           after.state_key))
    generation, tool = named(spans, "model_turn")[0], named(spans, "tool read_file")[0]
    for span in (generation, tool):
        assert span.context.trace_id == telemetry.trace_id_for("run-xyz")
        assert span.parent.span_id == telemetry.agent_span_id("run-xyz--backend--3")
        assert meta(span, "attempt") == 2 and span.attributes["langfuse.session.id"] == "run"


# ---- the report -------------------------------------------------------------------------------


def observation(kind, name, start, seconds, **fields):
    iso = lambda s: telemetry._iso(s)  # noqa: E731
    return {"type": kind, "name": name, "startTime": iso(start), "endTime": iso(start + seconds), **fields}


def test_metrics_summary():
    t = 1_800_000_000.0
    report = metrics.summarize([
        observation("GENERATION", "model_turn", t, 4, model="m", completionStartTime=telemetry._iso(t + 1),
                    usageDetails={"input": 100, "output": 50, "cache_read_input_tokens": 300}, costDetails={"total": 0.01},
                    metadata={"agent": "backend", "attempt": "1", "context_tokens": "400", "context_used": "0.4",
                              "output_tokens_per_second": "16.7"}),
        observation("GENERATION", "model_turn", t + 5, 1, model="m", level="ERROR",
                    metadata={"agent": "backend", "attempt": "2", "error_kind": "rate_limited"}),
        observation("TOOL", "tool read_file", t + 6, 0.2, metadata={"tool": "read_file", "outcome": "blocked", "repeated": "1",
                                                                     "result_chars": "40"}),
        observation("AGENT", "agent backend", t, 10, metadata={"agent": "backend", "attempt": "1", "agent_status": "done",
                                                                "turns": "2", "max_tokens_cuts": "0"}),
        observation("SPAN", "run", t, 120, metadata={"status": "done", "duration_s": "120", "paused_s": "5",
                                                     "waiting_for_person_s": "0", "agents": '{"backend": "done"}'}),
    ])
    assert report["1_model_calls"]["m"]["calls"] == 1 and report["1_model_calls"]["m"]["ttft_p50_s"] == pytest.approx(1)
    assert report["2_tools"]["read_file"] == {"calls": 1, "errors": 0, "blocked": 1, "repeated": 1, "replayed": 0,
                                              "p50_ms": 200, "max_result_chars": 40}
    tokens = report["3_tokens_by_agent"]["backend"]
    assert tokens["cache_hit_ratio"] == 0.75 and tokens["cost_usd"] == 0.01 and tokens["max_context_used"] == 0.4
    assert report["4_cost"]["usd_per_minute"] == pytest.approx(0.005)
    assert report["5_errors"] == {"model_errors_by_kind": {"rate_limited": 1}, "model_calls_after_a_retry": 1, "paused_s": 5.0}
    assert report["6_agents"][0]["status"] == "done" and report["9_run"]["duration_s"] == 120
    assert "1. Model calls" in metrics.render(report)


def test_a_durable_run_is_one_connected_trace(spans, tmp_path):
    pytest.importorskip("temporalio")
    import test_run_workflow as rw

    if rw.TEMPORAL is None:
        pytest.skip("the temporal CLI is not installed")
    router = rw.Router()

    async def test(env):
        return await env.client.execute_workflow(rw.RunWorkflow.run, rw.run_input(tmp_path), id="run-traced",
                                                 task_queue=rw.QUEUE)

    assert rw.with_server(router, test).status == "done"
    finished = spans.get_finished_spans()
    runs = [s for s in finished if s.name == "run"]
    agents = {s.name.removeprefix("agent "): s for s in finished if s.name.startswith("agent ")}
    assert runs[-1].attributes["langfuse.observation.metadata.status"] == "done"
    assert set(agents) == set(rw.AGENTS)
    trace_id = telemetry.trace_id_for("run-traced")
    assert all(s.context.trace_id == trace_id for s in finished)  # one trace
    agent_ids = {a.context.span_id for a in agents.values()}
    assert all(a.parent.span_id == runs[-1].context.span_id for a in agents.values())
    steps = [s for s in finished if s.name == "model_turn" or s.name.startswith("tool ")]
    assert len(steps) >= 10 and all(s.parent.span_id in agent_ids for s in steps)
