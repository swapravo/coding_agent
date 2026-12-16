"""OpenTelemetry traces of the agents, sent to a local Langfuse (docs/OBSERVABILITY_PLAN.md).

One trace per run:

    run                      (agent spans, waiting and paused spans)       metric 9
    └─ agent <name>          one span per attempt                          metrics 6, 9
       ├─ model_turn         a Langfuse generation: timing, tokens, cost   metrics 1, 3, 4, 5, 8
       └─ tool <name>        one span per tool call                        metric 2

Spans are off until `setup()` finds the Langfuse host and keys. Then they go over OTLP/HTTP to
<host>/api/public/otel. Without the keys every function here does nothing, so tests and runs
without Langfuse work as before.

The durable engine runs each step in a Temporal activity, maybe in another worker process and after
a crash. So the run and agent spans get fixed ids, made from the run's and the agent attempt's
workflow ids: every step finds its parent without shared memory. The run and agent spans are written
from the event log when they end (`EventLog` has the times), so they survive a restart too.

Prompts, PRDs and code do not go into the spans: only sizes, counts, times, tokens and costs.
"""

from __future__ import annotations

import base64
import contextvars
import hashlib
import json
import os
import random
import threading
import time
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import IdGenerator, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExporter
from opentelemetry.trace import NonRecordingSpan, SpanContext, Status, StatusCode, TraceFlags

TRACER = "coding_agent"
KEY_NAMES = ("LANGFUSE_HOST", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")
DEFAULT_ENV_FILE = Path(__file__).resolve().parent.parent / "observability" / "langfuse" / ".env"
PROJECT_ID = "coding-agent"  # set in observability/langfuse/docker-compose.yml
OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"  # public: prices and context lengths

_provider: TracerProvider | None = None
_lock = threading.Lock()


# ---- setup ----------------------------------------------------------------------------------


@dataclass
class LangfuseConfig:
    host: str
    public_key: str
    secret_key: str

    def basic_auth(self) -> str:
        return base64.b64encode(f"{self.public_key}:{self.secret_key}".encode()).decode()


def load_config(env_file: str | Path | None = None) -> LangfuseConfig | None:
    """The Langfuse host and keys: from the environment, else from `env_file` (only these three names)."""
    from coding_agent.providers import read_secret

    path = env_file if env_file is not None else (DEFAULT_ENV_FILE if DEFAULT_ENV_FILE.is_file() else None)
    values = [read_secret(name, path) for name in KEY_NAMES]
    if not all(values):
        return None
    return LangfuseConfig(values[0].rstrip("/"), values[1], values[2])


def setup(service: str, env_file: str | Path | None = None, exporter: SpanExporter | None = None) -> bool:
    """Start sending spans. With `exporter`, use it (tests); else send to Langfuse if it is configured.

    Returns False, and changes nothing, when there is nowhere to send spans.
    """
    global _provider
    if exporter is None:
        config = load_config(env_file)
        if config is None:
            return False
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(
            endpoint=f"{config.host}/api/public/otel/v1/traces",
            headers={"Authorization": f"Basic {config.basic_auth()}", "x-langfuse-ingestion-version": "4"},
        )
        processor: Any = BatchSpanProcessor(exporter, schedule_delay_millis=2000)
    else:
        processor = SimpleSpanProcessor(exporter)
    provider = TracerProvider(resource=Resource.create({"service.name": service}), id_generator=_FixedIds())
    provider.add_span_processor(processor)
    with _lock:
        if _provider is not None:
            _provider.shutdown()
        _provider = provider
    return True


def shutdown() -> None:
    """Send the spans that wait in the buffer, and stop."""
    global _provider
    with _lock:
        if _provider is not None:
            _provider.shutdown()
            _provider = None


def enabled() -> bool:
    return _provider is not None


def _tracer() -> trace.Tracer:
    return _provider.get_tracer(TRACER) if _provider is not None else trace.NoOpTracer()


# ---- fixed ids ------------------------------------------------------------------------------

_next_trace_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("next_trace_id", default=None)
_next_span_id: contextvars.ContextVar[int | None] = contextvars.ContextVar("next_span_id", default=None)


class _FixedIds(IdGenerator):
    """Random ids, except for a span that `_fixed_span` names in advance."""

    def generate_span_id(self) -> int:
        fixed = _next_span_id.get()
        if fixed is not None:
            _next_span_id.set(None)
            return fixed
        return random.getrandbits(64) or 1

    def generate_trace_id(self) -> int:
        fixed = _next_trace_id.get()
        if fixed is not None:
            _next_trace_id.set(None)
            return fixed
        return random.getrandbits(128) or 1


def _digest(prefix: str, key: str, bits: int) -> int:
    value = int(hashlib.sha256(f"{prefix}:{key}".encode()).hexdigest()[: bits // 4], 16)
    return value or 1


def trace_id_for(run_key: str) -> int:
    return _digest("trace", run_key, 128)


def run_span_id(run_key: str) -> int:
    return _digest("run", run_key, 64)


def agent_span_id(agent_key: str) -> int:
    return _digest("agent", agent_key, 64)


def trace_url(config: LangfuseConfig, run_key: str) -> str:
    return f"{config.host}/project/{PROJECT_ID}/traces/{trace_id_for(run_key):032x}"


def _parent(trace_id: int, span_id: int) -> otel_context.Context:
    span = NonRecordingSpan(SpanContext(trace_id=trace_id, span_id=span_id, is_remote=True,
                                        trace_flags=TraceFlags(TraceFlags.SAMPLED)))
    return trace.set_span_in_context(span)


def _fixed_span(name: str, *, trace_id: int, span_id: int, parent: otel_context.Context | None,
                start: float, end: float, attributes: Mapping[str, Any], error: str | None = None) -> None:
    """Write a span that already ended, with ids and times given."""
    if _provider is None:
        return
    tokens = (_next_trace_id.set(trace_id), _next_span_id.set(span_id))
    try:
        span = _tracer().start_span(name, context=parent or otel_context.Context(), start_time=_ns(start),
                                    attributes=_clean(attributes))
        if error:
            span.set_status(Status(StatusCode.ERROR, error[:500]))
        span.end(end_time=_ns(max(end, start)))
    finally:
        _next_trace_id.reset(tokens[0])
        _next_span_id.reset(tokens[1])


# ---- scope: who is running ------------------------------------------------------------------


@dataclass
class Scope:
    """What every span of an agent step carries: which run, agent, model and attempt."""

    run_id: str
    agent: str
    model: str = ""
    provider: str = ""
    attempt: int = 1
    engine: str = "temporal"
    extra: dict[str, Any] = field(default_factory=dict)

    def attributes(self) -> dict[str, Any]:
        return {
            **trace_attributes(self.run_id, self.engine, self.model),
            "langfuse.observation.metadata.agent": self.agent,
            "langfuse.observation.metadata.provider": self.provider,
            "langfuse.observation.metadata.attempt": self.attempt,
            **{f"langfuse.observation.metadata.{k}": v for k, v in self.extra.items()},
        }


_scope: contextvars.ContextVar[Scope | None] = contextvars.ContextVar("telemetry_scope", default=None)


def trace_attributes(run_id: str, engine: str, model: str) -> dict[str, Any]:
    """Trace-level attributes. Langfuse filters only by values set on every span, so each span has them."""
    return {
        "langfuse.trace.name": "run",
        "langfuse.session.id": run_id,
        "langfuse.trace.tags": [t for t in (engine, model) if t],
        "langfuse.trace.metadata.run_id": run_id,
    }


@contextmanager
def agent_scope(scope: Scope, *, run_key: str | None = None, agent_key: str | None = None) -> Iterator[None]:
    """Run a step of an agent. With run_key and agent_key (durable engine), its spans go under the
    agent span with the fixed id; without them, under the current span (local engine)."""
    token = _scope.set(scope)
    attached = None
    if run_key and agent_key and _provider is not None:
        attached = otel_context.attach(_parent(trace_id_for(run_key), agent_span_id(agent_key)))
    try:
        yield
    finally:
        if attached is not None:
            otel_context.detach(attached)
        _scope.reset(token)


@contextmanager
def span(name: str, attributes: Mapping[str, Any] | None = None) -> Iterator[trace.Span]:
    """A live span under the current one, with the scope's attributes."""
    scope = _scope.get()
    base = scope.attributes() if scope else {}
    with _tracer().start_as_current_span(name, attributes=_clean({**base, **(attributes or {})}),
                                         record_exception=False, set_status_on_exception=False) as current:
        yield current


# ---- the model call (metrics 1, 3, 4, 5, 8) ------------------------------------------------


@dataclass
class ModelInfo:
    prompt: float | None = None  # USD per input token
    completion: float | None = None  # USD per output token
    cache_read: float | None = None
    cache_write: float | None = None
    context_length: int | None = None


class Catalog:
    """Prices and context lengths of OpenRouter models, read once from OpenRouter's public model list."""

    def __init__(self, models: Mapping[str, ModelInfo] | None = None) -> None:
        self._models = dict(models) if models is not None else None
        self._lock = threading.Lock()

    def get(self, model: str) -> ModelInfo | None:
        with self._lock:
            if self._models is None:
                self._models = _fetch_openrouter_models()
        return self._models.get(model)


def _fetch_openrouter_models() -> dict[str, ModelInfo]:
    def price(value: Any) -> float | None:
        try:
            return float(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None

    try:
        with urllib.request.urlopen(OPENROUTER_MODELS_URL, timeout=10) as response:  # no key, no user data
            data = json.load(response).get("data", [])
    except (OSError, ValueError):
        return {}
    models: dict[str, ModelInfo] = {}
    for item in data:
        pricing = item.get("pricing") or {}
        models[item.get("id", "")] = ModelInfo(
            prompt=price(pricing.get("prompt")), completion=price(pricing.get("completion")),
            cache_read=price(pricing.get("input_cache_read")), cache_write=price(pricing.get("input_cache_write")),
            context_length=item.get("context_length"))
    return models


catalog = Catalog()


def cost_of(usage: Mapping[str, int], info: ModelInfo | None) -> dict[str, float] | None:
    if info is None or info.prompt is None or info.completion is None:
        return None
    parts = {
        "input": usage.get("input_tokens", 0) * info.prompt,
        "output": usage.get("output_tokens", 0) * info.completion,
        "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0) * (info.cache_read if info.cache_read is not None else info.prompt),
        "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0) * (info.cache_write if info.cache_write is not None else info.prompt),
    }
    parts["total"] = sum(parts.values())
    return parts


class ModelCall:
    """Measures one model call. `first_token()` at the first streamed piece; `done()` or `failed()` at the end."""

    def __init__(self, model: str, turn: int, max_tokens: int) -> None:
        self.model, self.turn, self.max_tokens = model, turn, max_tokens
        self.started = time.time()
        self.first: float | None = None
        self._cm = span("model_turn", {
            "langfuse.observation.type": "generation",
            "langfuse.observation.model.name": model,
            "gen_ai.request.model": model,
            "langfuse.observation.model.parameters": json.dumps({"max_tokens": max_tokens}),
            "langfuse.observation.metadata.turn": turn,
        })
        self.span = self._cm.__enter__()

    def first_token(self) -> None:
        if self.first is None:
            self.first = time.time()

    def done(self, usage: Mapping[str, int], stop_reason: str | None, provider_cost: float | None = None,
             text: str | None = None) -> None:
        ended = time.time()
        scope = _scope.get()
        info = catalog.get(self.model) if scope is not None and scope.provider == "openrouter" and enabled() else None
        details = {"input": usage.get("input_tokens", 0), "output": usage.get("output_tokens", 0),
                   "cache_read_input_tokens": usage.get("cache_read_input_tokens", 0),
                   "cache_creation_input_tokens": usage.get("cache_creation_input_tokens", 0)}
        context = details["input"] + details["cache_read_input_tokens"] + details["cache_creation_input_tokens"]
        attributes: dict[str, Any] = {
            "langfuse.observation.usage_details": json.dumps(details),
            "langfuse.observation.metadata.stop_reason": stop_reason or "",
            "langfuse.observation.metadata.context_tokens": context,
            "langfuse.observation.metadata.max_tokens_cut": stop_reason == "max_tokens",
        }
        cost = {"total": provider_cost} if provider_cost is not None else cost_of(usage, info)
        if cost:
            attributes["langfuse.observation.cost_details"] = json.dumps(cost)
            attributes["langfuse.observation.metadata.cost_source"] = "provider" if provider_cost is not None else "price_list"
        if info and info.context_length:
            attributes["langfuse.observation.metadata.context_window"] = info.context_length
            attributes["langfuse.observation.metadata.context_used"] = round(context / info.context_length, 4)
        if self.first is not None:
            attributes["langfuse.observation.completion_start_time"] = _iso(self.first)
            attributes["langfuse.observation.metadata.ttft_ms"] = int((self.first - self.started) * 1000)
            streaming = ended - self.first
            if streaming > 0:
                attributes["langfuse.observation.metadata.output_tokens_per_second"] = round(details["output"] / streaming, 1)
        if text and os.environ.get("CODING_AGENT_TRACE_CONTENT") == "1":
            attributes["langfuse.observation.output"] = json.dumps(text[:4000])
        if stop_reason in ("max_tokens", "refusal"):
            attributes["langfuse.observation.level"] = "WARNING"
        self.span.set_attributes(_clean(attributes))
        self._cm.__exit__(None, None, None)

    def failed(self, kind: str, message: str, status_code: int | None) -> None:
        self.span.set_attributes(_clean({
            "langfuse.observation.level": "ERROR",
            "langfuse.observation.status_message": message[:500],
            "langfuse.observation.metadata.error_kind": kind,
            "langfuse.observation.metadata.status_code": status_code if status_code is not None else "",
        }))
        self.span.set_status(Status(StatusCode.ERROR, message[:500]))
        self._cm.__exit__(None, None, None)


# ---- tool calls (metric 2) -----------------------------------------------------------------


@contextmanager
def tool_call(name: str, tool_input: Any, repeated: int) -> Iterator[dict[str, Any]]:
    """A span for one tool call. The caller puts the outcome in the yielded dict: result, is_error, replayed."""
    outcome: dict[str, Any] = {}
    size = len(json.dumps(tool_input, default=str)) if tool_input is not None else 0
    with span(f"tool {name}", {"langfuse.observation.type": "tool",
                               "langfuse.observation.metadata.tool": name,
                               "langfuse.observation.metadata.input_chars": size,
                               "langfuse.observation.metadata.repeated": repeated}) as current:
        yield outcome
        result = str(outcome.get("result", ""))
        is_error = bool(outcome.get("is_error"))
        blocked = is_error and "blocked" in result.lower()
        status = "blocked" if blocked else "error" if is_error else "ok"
        attributes = {"langfuse.observation.metadata.outcome": status,
                      "langfuse.observation.metadata.result_chars": len(result),
                      "langfuse.observation.metadata.replayed": bool(outcome.get("replayed"))}
        if is_error:
            attributes["langfuse.observation.level"] = "WARNING" if blocked else "ERROR"
            attributes["langfuse.observation.status_message"] = result[:300]
        current.set_attributes(_clean(attributes))


def same_calls_before(messages: list[dict[str, Any]], name: str, tool_input: Any) -> int:
    """How many times the agent made this exact call before (same tool, same input): a sign of a loop."""
    wanted = json.dumps(tool_input, sort_keys=True, default=str)
    count = 0
    for message in messages[:-1]:  # the last message holds the current call
        if message.get("role") != "assistant" or not isinstance(message.get("content"), list):
            continue
        for block in message["content"]:
            if (isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") == name
                    and json.dumps(block.get("input"), sort_keys=True, default=str) == wanted):
                count += 1
    return count


# ---- agent and run spans (metrics 6, 9) ------------------------------------------------------


def agent_attributes(status: str, error: str | None, error_kind: str | None, turns: int,
                     stop_reasons: Mapping[str, int], usage: Mapping[str, int], *, turns_this_attempt: int | None = None,
                     tool_calls: int | None = None, retries: int = 0, api_errors: int = 0) -> dict[str, Any]:
    """The end-of-agent attributes. The same for both engines."""
    level = {"done": "DEFAULT", "skipped": "DEFAULT", "stopped": "WARNING", "max_turns": "WARNING"}.get(status, "ERROR")
    attributes: dict[str, Any] = {
        "langfuse.observation.metadata.agent_status": status,
        "langfuse.observation.metadata.error_kind": error_kind or "",
        "langfuse.observation.metadata.turns": turns,
        "langfuse.observation.metadata.turns_this_attempt": turns if turns_this_attempt is None else turns_this_attempt,
        "langfuse.observation.metadata.max_turns_hit": status == "max_turns",
        "langfuse.observation.metadata.max_tokens_cuts": stop_reasons.get("max_tokens", 0),
        "langfuse.observation.metadata.stop_reasons": json.dumps(dict(stop_reasons)),
        "langfuse.observation.metadata.retries": retries,
        "langfuse.observation.metadata.api_errors": api_errors,
        "langfuse.observation.metadata.input_tokens": usage.get("input_tokens", 0),
        "langfuse.observation.metadata.output_tokens": usage.get("output_tokens", 0),
        "langfuse.observation.metadata.cache_read_input_tokens": usage.get("cache_read_input_tokens", 0),
        "langfuse.observation.level": level,
    }
    if tool_calls is not None:
        attributes["langfuse.observation.metadata.tool_calls"] = tool_calls
    if error:
        attributes["langfuse.observation.status_message"] = error[:500]
    return _clean(attributes)


def _read_events(run_dir: Path) -> dict[str, list[dict[str, Any]]]:
    folder = run_dir / "events"
    events: dict[str, list[dict[str, Any]]] = {}
    if folder.is_dir():
        for path in sorted(folder.glob("*.jsonl")):
            lines = path.read_text(encoding="utf-8").splitlines()
            events[path.stem] = [json.loads(line) for line in lines if line.strip()]
    return events


def agent_attempt_span(run_dir: str | Path, run_key: str, agent: str, status: str, error: str | None,
                       model: str = "", engine: str = "temporal") -> None:
    """Write the span of the agent's last attempt, from its stage events (call it when the attempt ends)."""
    if _provider is None:
        return
    run_dir = Path(run_dir)
    events = _read_events(run_dir).get(agent, [])
    started = next((e for e in reversed(events) if e.get("kind") == "stage" and e.get("status") == "running"), None)
    if started is None:
        return
    since = events.index(started)
    window = events[since:]
    done = next((e for e in reversed(window) if e.get("kind") == "done"), {})
    turns = [e for e in window if e.get("kind") == "turn"]
    usage = done.get("usage") or (turns[-1].get("usage") if turns else {}) or {}
    agent_status = done.get("status", status)
    attributes = {
        **trace_attributes(run_dir.name, engine, model),
        "langfuse.observation.type": "agent",
        "langfuse.observation.metadata.agent": agent,
        "langfuse.observation.metadata.attempt": started.get("attempt", 1),
        "langfuse.observation.metadata.status": status,
        **agent_attributes(agent_status, error or done.get("error"), done.get("error_kind"),
                           done.get("turns", len(turns)), _count(t.get("stop_reason") for t in turns), usage,
                           turns_this_attempt=len(turns), tool_calls=sum(1 for e in window if e.get("kind") == "tool"),
                           retries=sum(1 for e in window if e.get("kind") == "retry"),
                           api_errors=sum(1 for e in window if e.get("kind") == "api_error")),
    }
    if status == "failed":  # the run's view wins: a child that failed is an error even without a done event
        attributes["langfuse.observation.level"] = "ERROR"
    is_error = attributes["langfuse.observation.level"] == "ERROR"
    child = started.get("child") or f"{run_key}--{agent}--{started.get('attempt', 1)}"
    _fixed_span(f"agent {agent}", trace_id=trace_id_for(run_key), span_id=agent_span_id(child),
                parent=_parent(trace_id_for(run_key), run_span_id(run_key)), start=started["t"],
                end=time.time(), attributes=attributes,
                error=(error or done.get("error") or status) if is_error else None)


def run_span(run_dir: str | Path, run_key: str, status: str, model: str = "", engine: str = "temporal",
             final: bool = True) -> None:
    """Write the run span. Called when the run starts (open, so the trace exists) and when it ends."""
    if _provider is None:
        return
    run_dir = Path(run_dir)
    events = _read_events(run_dir)
    times = [e["t"] for log in events.values() for e in log if "t" in e]
    now = time.time()
    start = min(times) if times else now
    attributes: dict[str, Any] = {**trace_attributes(run_dir.name, engine, model),
                                  "langfuse.observation.type": "span",
                                  "langfuse.observation.metadata.status": status}
    trace_id, parent = trace_id_for(run_key), _parent(trace_id_for(run_key), run_span_id(run_key))
    if final:
        waits = _intervals(events.get("run", []), "needs_attention", _next_decision(events), now)
        pauses = [w for agent, log in events.items() if agent != "run"
                  for w in _intervals(log, "paused", lambda e, _l: e.get("kind") == "resumed", now)]
        statuses = {agent: _last_stage(log) for agent, log in events.items() if agent != "run" and _last_stage(log)}
        attributes.update({
            "langfuse.observation.metadata.duration_s": round(now - start, 1),
            "langfuse.observation.metadata.waiting_for_person_s": round(sum(b - a for a, b in waits), 1),
            "langfuse.observation.metadata.paused_s": round(sum(b - a for a, b in pauses), 1),
            "langfuse.observation.metadata.agents": json.dumps(statuses),
            "langfuse.observation.metadata.agents_done": sum(1 for s in statuses.values() if s == "done"),
            "langfuse.observation.metadata.agents_skipped": sum(1 for s in statuses.values() if s == "skipped"),
            "langfuse.observation.metadata.needs_attention": sum(1 for e in events.get("run", []) if e.get("kind") == "needs_attention"),
            "langfuse.observation.level": "DEFAULT" if status == "done" else "WARNING",
        })
        for index, (a, b) in enumerate(waits):
            _fixed_span("waiting for a person", trace_id=trace_id, span_id=_digest("wait", f"{run_key}:{index}", 64),
                        parent=parent, start=a, end=b, attributes={**trace_attributes(run_dir.name, engine, model),
                                                                    "langfuse.observation.level": "WARNING"})
        for index, (a, b) in enumerate(pauses):
            _fixed_span("paused: no credits", trace_id=trace_id, span_id=_digest("pause", f"{run_key}:{index}", 64),
                        parent=parent, start=a, end=b, attributes={**trace_attributes(run_dir.name, engine, model),
                                                                    "langfuse.observation.level": "WARNING"})
    _fixed_span("run", trace_id=trace_id, span_id=run_span_id(run_key), parent=None, start=start,
                end=now if final else start, attributes=attributes)


def _next_decision(events: dict[str, list[dict[str, Any]]]) -> Any:
    """The end of a wait for a person: the next stage event (a retry starts, or an agent is skipped)."""
    stage_times = sorted(e["t"] for agent, log in events.items() if agent != "run"
                         for e in log if e.get("kind") == "stage" and e.get("status") in ("running", "skipped"))

    def ends(event: dict[str, Any], _log: list[dict[str, Any]]) -> float | None:
        return next((t for t in stage_times if t > event["t"]), None)

    return ends


def _intervals(log: list[dict[str, Any]], start_kind: str, end: Any, now: float) -> list[tuple[float, float]]:
    """(start, end) pairs: from each `start_kind` event to the event `end` picks, or to now."""
    pairs: list[tuple[float, float]] = []
    for index, event in enumerate(log):
        if event.get("kind") != start_kind:
            continue
        if start_kind == "needs_attention":
            stop = end(event, log)
        else:
            stop = next((e["t"] for e in log[index + 1:] if end(e, log)), None)
        pairs.append((event["t"], stop if stop is not None else now))
    return pairs


def _last_stage(log: list[dict[str, Any]]) -> str | None:
    stage = [e for e in log if e.get("kind") == "stage"]
    return stage[-1].get("status") if stage else None


def _count(values: Any) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[str(value)] = counts.get(str(value), 0) + 1
    return counts


# ---- helpers --------------------------------------------------------------------------------


def _ns(seconds: float) -> int:
    return int(seconds * 1_000_000_000)


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


def _clean(attributes: Mapping[str, Any]) -> dict[str, Any]:
    """OpenTelemetry takes str, bool, int, float, or lists of them; None is left out."""
    out: dict[str, Any] = {}
    for key, value in attributes.items():
        if value is None:
            continue
        if isinstance(value, (str, bool, int, float)) or (isinstance(value, list) and all(isinstance(v, str) for v in value)):
            out[key] = value
        else:
            out[key] = json.dumps(value, default=str)
    return out


def quietly(function: Any, *args: Any, **kwargs: Any) -> Any:
    """Call a telemetry function. A failure is logged, never raised: tracing must not break a run."""
    try:
        return function(*args, **kwargs)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(TRACER).warning("telemetry failed", exc_info=True)
        return None
