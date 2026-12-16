"""The agent loop: send the task to the model, run its tool calls, repeat until it is done.

The loop is a manual tool-use loop on the Messages API. It is used for every agent.
For the coder agent, it also runs quality gates (syntax check and project rules, both
AST-based) when the model says it is done. If a gate finds problems, the problems go
back to the model, and the loop continues. This repeats at most MAX_GATE_ROUNDS times.

The loop is made of steps (see docs/TEMPORAL_PLAN.md, phase 1):

- All the data of a run is in one `AgentState`. It is plain data and it can be written
  to JSON and read back (`save_state`, `load_state`).
- `next_action(state, max_turns)` says what to do next. It does not change anything.
- The effects are separate functions: `model_turn` (one model call), `run_tool` (one tool
  call), `run_checks` (the gates) and `write_report`.
- The pure functions `apply_turn`, `apply_tool_result`, `apply_checks` and `finish` put the
  result of an effect into the state. They return the events for the page. They do no I/O.

API errors become typed errors (`OutOfCredits`, `RateLimited`, `Unavailable`, `AuthFailed`,
`BadRequest`). Tool calls that are not safe to run twice keep their result in a ledger by
call id, so a step that runs again after a crash does not change the files twice.

`run_agent` calls these steps in a `while` loop. It can start from a saved state, so a run
that stopped (no credits, rate limit, network, a crash) can continue from its last step.
A later phase calls the same steps from Temporal activities.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

import anthropic

from . import telemetry
from .agents import AgentSpec
from .tools import ToolResult
from .tools import graph
from .tools import run_tool as dispatch_tool
from .tools.paths import use_workspace
from .tools.write import atomic_write_bytes

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_MAX_TOKENS = 64_000  # streamed, so a large value is safe
DEFAULT_MAX_TURNS = 80
MAX_GATE_ROUNDS = 2
MAX_TOOL_RESULT_CHARS = 60_000
STATE_VERSION = 1

# Tools that change files. The loop records the paths for the report.
WRITE_TOOLS = {"write_file", "replace_symbol", "add_symbol", "delete_symbol"}
# Tools that are not safe to run twice (a second add_symbol adds a second copy; a second
# write_file without overwrite fails). With a ledger, their result is stored by call id.
RECORDED_TOOLS = WRITE_TOOLS

# A run with one of these statuses stopped before its work was complete, and it can continue
# from its saved state. "stopped" is a stop by the user here; a stop by the model is final.
RESUMABLE = {"api_error", "stopped", "max_turns"}

EventHandler = Callable[[str, dict[str, Any]], None]
Event = tuple[str, dict[str, Any]]


@dataclass
class RunResult:
    status: str  # done | failed | max_turns | refused | max_tokens | api_error | stopped
    final_text: str = ""
    turns: int = 0
    files_written: list[str] = field(default_factory=list)
    gate_rounds: int = 0
    usage: dict[str, int] = field(default_factory=lambda: {
        "input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
    })
    error: str | None = None
    error_kind: str | None = None  # for api_error: out_of_credits | rate_limited | unavailable | auth_failed | bad_request


# ---- typed model errors --------------------------------------------------------------------


class ModelError(Exception):
    """A model call that failed. `retryable` says if the same call can work later without a change."""

    kind = "model_error"
    retryable = False

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class OutOfCredits(ModelError):
    kind = "out_of_credits"  # not retried automatically: the run waits until the account has credits


class RateLimited(ModelError):
    kind, retryable = "rate_limited", True


class Unavailable(ModelError):
    kind, retryable = "unavailable", True  # network, timeout, 5xx, overloaded


class AuthFailed(ModelError):
    kind = "auth_failed"


class BadRequest(ModelError):
    kind = "bad_request"


def classify_api_error(error: Exception) -> ModelError:
    """Map an SDK error to a typed error."""
    if isinstance(error, anthropic.APIConnectionError):  # includes timeouts
        return Unavailable("could not reach the API.")
    if not isinstance(error, anthropic.APIStatusError):
        return ModelError(str(error))
    status = error.status_code
    message = f"API error, HTTP status {status}: {error.message}"
    # 402 is OpenRouter's "no credits". The Anthropic API answers 400 with a message about the
    # credit balance; there is no stable code for it, so the text is checked.
    if status == 402 or (status == 400 and "credit balance" in str(error.message).lower()):
        return OutOfCredits(message, status)
    if status == 429:
        return RateLimited("rate limited. Wait and run again.", status)
    if status in (401, 403):
        return AuthFailed(message, status)
    if status >= 500 or status in (408, 409):
        return Unavailable(message, status)
    return BadRequest(message, status)


class Ledger(Protocol):
    def get(self, call_id: str) -> ToolResult | None: ...
    def put(self, call_id: str, result: ToolResult) -> None: ...


# ---- state -----------------------------------------------------------------------------------


def _zero_usage() -> dict[str, int]:
    return {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


@dataclass
class AgentState:
    """All the data of one agent run. Plain data only, so it can be saved as JSON."""

    agent: str
    messages: list[dict[str, Any]]
    phase: str = "model"  # model | tools | check | finished
    status: str = "running"  # running, or a RunResult status
    turn: int = 0  # model turns that completed
    called: list[str] = field(default_factory=list)  # tools that ran without an error
    written: list[str] = field(default_factory=list)  # paths, in the order of the first write
    gate_rounds: int = 0
    usage: dict[str, int] = field(default_factory=_zero_usage)
    pending_calls: list[dict[str, Any]] = field(default_factory=list)  # tool calls of the last turn not yet run
    tool_results: list[dict[str, Any]] = field(default_factory=list)  # results of the calls that ran
    final_text: str = ""
    error: str | None = None
    error_kind: str | None = None
    version: int = STATE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentState:
        if data.get("version") != STATE_VERSION:
            raise ValueError(f"state version {data.get('version')!r} is not supported (expected {STATE_VERSION}).")
        known = set(cls.__dataclass_fields__)
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"unknown field(s) in the state: {', '.join(unknown)}.")
        return cls(**data)


def new_state(spec: AgentSpec, user_message: str) -> AgentState:
    return AgentState(agent=spec.name, messages=[{"role": "user", "content": user_message}])


def save_state(path: str | Path, state: AgentState) -> None:
    """Write the state as JSON, through a temporary file and a rename (a crash never leaves half a file)."""
    data = json.dumps(state.to_dict(), ensure_ascii=False, indent=1).encode("utf-8")
    atomic_write_bytes(Path(path), data)


def load_state(path: str | Path) -> AgentState:
    return AgentState.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


def can_resume(state: AgentState) -> bool:
    return state.phase != "finished" and state.status in RESUMABLE | {"running"}


def resume(state: AgentState) -> None:
    """Make a stopped state ready to run again. The work that finished is kept."""
    if not can_resume(state):
        raise ValueError(f"a run with status '{state.status}' cannot continue.")
    state.status = "running"
    state.error = None
    state.error_kind = None


def result_of(state: AgentState) -> RunResult:
    return RunResult(status=state.status, final_text=state.final_text, turns=state.turn,
                     files_written=list(state.written), gate_rounds=state.gate_rounds,
                     usage=dict(state.usage), error=state.error, error_kind=state.error_kind)


# ---- tool input validation -----------------------------------------------------------------
# The API streams tool inputs eagerly (eager_input_streaming). It no longer checks them,
# so the loop checks each input against the tool schema before it runs the tool.

_JSON_TYPES = {
    "string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict,
}


def validate_input(schema: dict[str, Any], data: Any) -> str | None:
    if not isinstance(data, dict):
        return "input must be an object."
    properties = schema.get("properties", {})
    for name in schema.get("required", []):
        if name not in data:
            return f"missing required field '{name}'."
    if schema.get("additionalProperties") is False:
        extra = sorted(set(data) - set(properties))
        if extra:
            return f"unknown field(s): {', '.join(extra)}."
    for name, value in data.items():
        expected = properties.get(name, {}).get("type")
        if expected is None:
            continue
        python_type = _JSON_TYPES[expected]
        if isinstance(value, bool) and expected in ("integer", "number"):
            return f"field '{name}' must be {expected}."
        if not isinstance(value, python_type):
            return f"field '{name}' must be {expected}."
    return None


# ---- decisions (pure) ----------------------------------------------------------------------


def next_action(state: AgentState, max_turns: int) -> str:
    """What the loop does next: model_turn | run_tool | check | max_turns | finished."""
    if state.status != "running" or state.phase == "finished":
        return "finished"
    if state.phase == "tools":
        return "run_tool"
    if state.phase == "check":
        return "check"
    if state.turn >= max_turns:
        return "max_turns"
    return "model_turn"


def finish(state: AgentState, status: str, error: str | None, kind: str | None = None) -> list[Event]:
    """End the run. A run that stopped before its work was complete keeps its phase, so it can continue."""
    state.status = status
    state.error = error
    state.error_kind = kind
    if status not in RESUMABLE:
        state.phase = "finished"
    return [("done", {"status": status, "error": error, "error_kind": kind, "turns": state.turn,
                      "files": len(state.written), "usage": dict(state.usage)})]


@dataclass
class Turn:
    """The result of one model call, as plain data."""

    stop_reason: str | None
    content: list[dict[str, Any]]
    usage: dict[str, int]
    refusal_category: str | None = None


def apply_turn(state: AgentState, turn: Turn) -> list[Event]:
    state.turn += 1
    for key in state.usage:
        state.usage[key] += turn.usage.get(key, 0) or 0
    events: list[Event] = [("turn", {"turn": state.turn, "stop_reason": turn.stop_reason, "usage": dict(state.usage)})]

    if turn.stop_reason == "refusal":
        state.final_text = _text_of(turn.content)
        return events + finish(state, "refused", f"the model declined the request (category: {turn.refusal_category}).")

    # PLAN: what the model thought and said before it acts.
    for block in turn.content:
        kind = block.get("type")
        if kind == "thinking" and block.get("thinking"):
            events.append(("think", {"turn": state.turn, "text": _preview(block["thinking"], 1500)}))
        elif kind == "text" and str(block.get("text", "")).strip() and turn.stop_reason != "end_turn":
            events.append(("plan", {"turn": state.turn, "text": _preview(block["text"], 1500)}))
    state.messages.append({"role": "assistant", "content": turn.content})
    tool_calls = [{"id": b.get("id"), "name": b.get("name"), "input": b.get("input")}
                  for b in turn.content if b.get("type") == "tool_use"]

    if turn.stop_reason == "max_tokens":
        if tool_calls:  # the last call can be cut. Do not run it.
            cut = [{"type": "tool_result", "tool_use_id": c["id"], "is_error": True,
                    "content": "Your output reached the length limit before this call was complete. "
                               "Do not run it again with the same size. Write smaller pieces."} for c in tool_calls]
            state.messages.append({"role": "user", "content": cut})
        else:
            state.messages.append({"role": "user", "content": "Your output reached the length limit. Continue from where you stopped."})
        return events

    if turn.stop_reason == "pause_turn":
        return events

    if turn.stop_reason == "tool_use":
        state.pending_calls = tool_calls
        state.tool_results = []
        state.phase = "tools"
        if not tool_calls:
            _close_tools(state)
        return events

    if turn.stop_reason == "end_turn":
        state.final_text = _text_of(turn.content)
        state.phase = "check"
        return events

    # any other stop reason, for example model_context_window_exceeded
    state.final_text = _text_of(turn.content)
    return events + finish(state, "stopped", f"stopped with reason '{turn.stop_reason}'.")


def act_event(state: AgentState, call: dict[str, Any]) -> Event:
    return ("act", {"turn": state.turn, "name": call["name"], "input": _summary(call["input"])})


def apply_tool_result(state: AgentState, call: dict[str, Any], outcome: ToolResult, ms: int) -> list[Event]:
    """Record the result of the first pending tool call. After the last one, the results go to the model."""
    if not state.pending_calls or state.pending_calls[0]["id"] != call["id"]:
        raise ValueError(f"tool call {call.get('id')!r} is not the next pending call.")
    state.pending_calls.pop(0)
    name = call["name"]
    events: list[Event] = [
        ("observe", {"turn": state.turn, "name": name, "is_error": outcome.is_error,  # OBSERVE
                     "ms": ms, "text": _preview(outcome.content, 700)}),
    ]
    if name in WRITE_TOOLS and not outcome.is_error:
        path = (call["input"] or {}).get("path") if isinstance(call["input"], dict) else None
        if isinstance(path, str) and path not in state.written:
            state.written.append(path)
    if not outcome.is_error and name not in state.called:
        state.called.append(name)
    events.append(("tool", {"name": name, "input": _summary(call["input"]), "is_error": outcome.is_error}))
    block: dict[str, Any] = {"type": "tool_result", "tool_use_id": call["id"], "content": _truncate(outcome.content)}
    if outcome.is_error:
        block["is_error"] = True
    state.tool_results.append(block)
    if not state.pending_calls:
        _close_tools(state)
    return events


def _close_tools(state: AgentState) -> None:
    state.messages.append({"role": "user", "content": state.tool_results})  # all results in one message
    state.tool_results = []
    state.phase = "model"


def apply_checks(state: AgentState, spec: AgentSpec, gate_problems: list[str]) -> list[Event]:
    """Decide the end of the run: finish, or send the problems back to the model."""
    problems: list[str] = []
    missing = [t for t in spec.required_tools if t not in state.called]
    if missing:
        problems.append("You did not use the required tool(s): " + ", ".join(missing)
                        + ". Use them now, as your instructions say. Then give your final message again.")
    problems += gate_problems
    if missing and state.gate_rounds >= MAX_GATE_ROUNDS:
        return finish(state, "failed", "the agent did not use the required tool(s): " + ", ".join(missing))
    if problems:
        state.gate_rounds += 1
        state.messages.append({"role": "user", "content": (
            "The automatic checks found problems. Fix each one. Then give your final message again.\n\n"
            + "\n\n".join(problems))})
        state.phase = "model"
        return [("gate", {"round": state.gate_rounds, "problems": problems})]
    if spec.report_file and state.final_text and spec.report_file not in state.written:
        state.written.append(spec.report_file)
    return finish(state, "done", None)


# ---- effects -------------------------------------------------------------------------------


@dataclass
class ModelConfig:
    """What `model_turn` needs to call the model. Built once per run by `model_config`."""

    client: Any
    model: str
    system: str
    tools: list[dict[str, Any]]
    max_tokens: int
    extra: dict[str, Any]


def model_config(spec: AgentSpec, *, client: Any, model: str, effort: str, max_tokens: int, compat: bool) -> ModelConfig:
    definitions = spec.definitions()
    # eager_input_streaming: tool inputs (file contents) stream as they are written.
    # compat=True is for models that are not Claude models: they get none of the Claude-only fields.
    tools = [dict(d) if compat else {**d, "eager_input_streaming": True} for d in definitions]
    extra = {} if compat else {
        "thinking": {"type": "adaptive"}, "output_config": {"effort": effort}, "cache_control": {"type": "ephemeral"},
    }
    return ModelConfig(client=client, model=model, system=spec.system_prompt, tools=tools, max_tokens=max_tokens, extra=extra)


def model_turn(state: AgentState, config: ModelConfig, emit: EventHandler) -> Turn:
    """One model call. The text streams to `emit` as it is written. An API error is raised as a ModelError.

    The call is traced as a Langfuse generation: time to the first token, tokens, cost (telemetry.py).
    """
    traced = telemetry.ModelCall(config.model, state.turn + 1, config.max_tokens)
    try:
        with config.client.messages.stream(
            model=config.model,
            max_tokens=config.max_tokens,
            system=config.system,
            tools=config.tools,
            messages=state.messages,
            **config.extra,
        ) as stream:
            _relay_deltas(stream, emit, traced.first_token)  # the page shows the text as it is written
            response = stream.get_final_message()
    except (anthropic.APIConnectionError, anthropic.APIStatusError) as error:
        typed = classify_api_error(error)
        traced.failed(typed.kind, typed.message, typed.status_code)
        raise typed from error
    except BaseException as error:
        traced.failed("internal", f"{type(error).__name__}: {error}", None)
        raise
    usage = {key: getattr(response.usage, key, 0) or 0 for key in _zero_usage()}
    category = getattr(getattr(response, "stop_details", None), "category", None)
    content = [_block_to_dict(b) for b in response.content]
    traced.done(usage, response.stop_reason, _provider_cost(response.usage), _text_of(content))
    return Turn(stop_reason=response.stop_reason, content=content, usage=usage, refusal_category=category)


def _provider_cost(usage: Any) -> float | None:
    """The cost in USD, when the provider sends it (OpenRouter puts `cost` in the usage)."""
    cost = getattr(usage, "cost", None)
    if cost is None:
        cost = (getattr(usage, "model_extra", None) or {}).get("cost")
    try:
        return float(cost) if cost is not None else None
    except (TypeError, ValueError):
        return None


def tool_schemas(spec: AgentSpec) -> dict[str, dict[str, Any]]:
    return {d["name"]: d["input_schema"] for d in spec.definitions()}


def run_tool(spec: AgentSpec, call: dict[str, Any], schemas: dict[str, dict[str, Any]]) -> ToolResult:
    """Run one tool call in the current workspace. A failure becomes an error result for the model."""
    name, tool_input = call["name"], call["input"]
    if name not in schemas:
        return ToolResult(f"Unknown tool: {name}. Your tools: {', '.join(schemas)}.", is_error=True)
    problem = validate_input(schemas[name], tool_input)
    if problem:
        return ToolResult(f"Invalid input for {name}: {problem}", is_error=True)
    if name in spec.extra_tools:
        try:
            return ToolResult(spec.extra_tools[name][1](**tool_input))
        except Exception as error:  # a tool failure goes back to the model
            return ToolResult(str(error), is_error=True)
    return dispatch_tool(name, tool_input)


def call_key(state: AgentState, call: dict[str, Any]) -> str:
    """The ledger key of the next pending call: turn, position in the turn, and the id from the model.

    The turn and the position make the key unique even if a provider uses the same id twice.
    """
    return f"{state.turn:04d}-{len(state.tool_results):02d}-{call.get('id')}"


def run_tool_once(spec: AgentSpec, state: AgentState, call: dict[str, Any], schemas: dict[str, dict[str, Any]],
                  ledger: Ledger | None) -> ToolResult:
    """Run the next pending call. A recorded call that already ran returns its stored result."""
    repeated = telemetry.same_calls_before(state.messages, call["name"], call["input"]) if telemetry.enabled() else 0
    with telemetry.tool_call(call["name"], call["input"], repeated) as traced:
        replayed = False
        if ledger is None or call["name"] not in RECORDED_TOOLS:
            outcome = run_tool(spec, call, schemas)
        else:
            key = call_key(state, call)
            stored = ledger.get(key)
            if stored is not None:
                outcome, replayed = stored, True
            else:
                outcome = run_tool(spec, call, schemas)
                ledger.put(key, outcome)
        traced.update(result=outcome.content, is_error=outcome.is_error, replayed=replayed)
    return outcome


def run_checks(spec: AgentSpec, state: AgentState, root: Path) -> list[str]:
    """The problems that the gates find. The gates run at most MAX_GATE_ROUNDS times in a run."""
    problems: list[str] = []
    if state.gate_rounds < MAX_GATE_ROUNDS:
        for gate in spec.gates:
            problems += gate(root)
    return problems


def write_report(spec: AgentSpec, state: AgentState, root: Path) -> None:
    if state.status == "done" and spec.report_file and state.final_text:
        (root / spec.report_file).write_text(state.final_text + "\n", encoding="utf-8")


# ---- the loop ------------------------------------------------------------------------------


def run_agent(
    spec: AgentSpec,
    user_message: str,
    workspace: str | Path,
    *,
    client: Any | None = None,
    model: str = DEFAULT_MODEL,
    effort: str = "high",
    max_turns: int = DEFAULT_MAX_TURNS,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    compat: bool = False,
    cancel: Any | None = None,  # a threading.Event. When it is set, the run stops before its next turn.
    on_event: EventHandler | None = None,
    state: AgentState | None = None,  # a saved state to continue. Then user_message is not used.
    on_state: Callable[[AgentState], None] | None = None,  # called after each step, for example to save the state
    ledger: Ledger | None = None,  # stores the results of RECORDED_TOOLS by call id
    trace: telemetry.Scope | None = None,  # run, agent and provider for the spans; None: a run of its own
) -> RunResult:
    client = client or anthropic.Anthropic()
    emit = on_event or (lambda kind, data: None)
    resumed = state is not None
    if state is None:
        state = new_state(spec, user_message)
    else:
        if state.agent != spec.name:
            raise ValueError(f"the saved state is for agent '{state.agent}', not '{spec.name}'.")
        resume(state)
    config = model_config(spec, client=client, model=model, effort=effort, max_tokens=max_tokens, compat=compat)
    schemas = tool_schemas(spec)
    save = on_state or (lambda s: None)

    stop_reasons: dict[str, int] = {}

    def emit_all(events: list[Event]) -> None:
        for kind, data in events:
            if kind == "turn":
                reason = str(data.get("stop_reason"))
                stop_reasons[reason] = stop_reasons.get(reason, 0) + 1
            emit(kind, data)

    scope = trace or telemetry.Scope(run_id=f"cli-{int(time.time())}-{spec.name}", agent=spec.name, model=model,
                                     engine="cli")
    with telemetry.agent_scope(scope), telemetry.span(f"agent {spec.name}", {"langfuse.observation.type": "agent"}) as traced, \
            use_workspace(workspace) as root, graph.watching(root):
        emit("start", {"agent": spec.name, "model": model, "workspace": str(root), "resumed": resumed, "turn": state.turn})
        while True:
            action = next_action(state, max_turns)
            if action == "finished":
                break
            if action == "max_turns":
                emit_all(finish(state, "max_turns", f"reached the limit of {max_turns} turns."))
            elif action == "model_turn":
                if cancel is not None and cancel.is_set():
                    emit_all(finish(state, "stopped", "stopped by the user."))
                else:
                    try:
                        turn = model_turn(state, config, emit)
                    except ModelError as error:
                        emit_all(finish(state, "api_error", error.message, error.kind))
                    else:
                        emit_all(apply_turn(state, turn))
            elif action == "run_tool":
                call = state.pending_calls[0]
                emit(*act_event(state, call))  # ACT
                started = time.monotonic()
                outcome = run_tool_once(spec, state, call, schemas, ledger)
                emit_all(apply_tool_result(state, call, outcome, int((time.monotonic() - started) * 1000)))
            elif action == "check":
                events = apply_checks(state, spec, run_checks(spec, state, root))
                write_report(spec, state, root)
                emit_all(events)
            save(state)
        traced.set_attributes(telemetry.agent_attributes(state.status, state.error, state.error_kind, state.turn,
                                                         stop_reasons, state.usage))
    return result_of(state)


# ---- helpers -------------------------------------------------------------------------------


def _block_to_dict(block: Any) -> dict[str, Any]:
    """A response content block as a plain dict, in the form that the SDK sends back in a request.

    Thinking blocks must go back unchanged, so the dump keeps every field that the API set.
    """
    if isinstance(block, dict):
        return dict(block)
    if hasattr(block, "model_dump"):
        return block.model_dump(exclude_unset=True, mode="json", by_alias=True,
                                exclude=getattr(block, "__api_exclude__", None))
    return {k: v for k, v in vars(block).items() if not k.startswith("_")}


def _truncate(text: str) -> str:
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return text
    return text[:MAX_TOOL_RESULT_CHARS] + "\n... (result cut at the size limit)"


def _text_of(content: list[dict[str, Any]]) -> str:
    return "".join(str(b.get("text", "")) for b in content if b.get("type") == "text").strip()


FIRST_TOKEN_EVENTS = {"text", "thinking", "input_json", "content_block_delta"}


def _relay_deltas(stream: Any, emit: EventHandler, first_token: Callable[[], None] | None = None) -> None:
    """Send the text and the thinking of the model as they stream, in pieces of at most about 0.25 seconds.

    `first_token` is called at the first streamed piece of any kind (text, thinking, tool input).
    """
    if not hasattr(stream, "__iter__"):
        return
    pending: dict[str, list[str]] = {"text": [], "thinking": []}
    last = time.monotonic()

    def flush() -> None:
        for kind, parts in pending.items():
            if parts:
                emit("delta", {"channel": kind, "text": "".join(parts)})
                parts.clear()

    for event in stream:
        kind = getattr(event, "type", None)
        if first_token is not None and kind in FIRST_TOKEN_EVENTS:
            first_token()
            first_token = None
        if kind == "text":
            pending["text"].append(event.text)
        elif kind == "thinking":
            pending["thinking"].append(event.thinking)
        else:
            continue
        if time.monotonic() - last >= 0.25:
            flush()
            last = time.monotonic()
    flush()


def _preview(text: str, limit: int) -> str:
    text = text if isinstance(text, str) else str(text)
    return text if len(text) <= limit else text[:limit].rstrip() + f" ... ({len(text) - limit} more characters)"


def _summary(tool_input: Any) -> dict[str, Any]:
    """A short form of a tool input for logs. File contents are not logged."""
    if not isinstance(tool_input, dict):
        return {}
    short: dict[str, Any] = {}
    for key, value in tool_input.items():
        short[key] = value if isinstance(value, (int, float, bool)) or (isinstance(value, str) and len(value) <= 80) else f"<{type(value).__name__} {len(value)}>"
    return short


def jsonl_logger(path: str | Path) -> EventHandler:
    """An event handler that writes each event as one JSON line."""
    log = Path(path)
    log.parent.mkdir(parents=True, exist_ok=True)

    def handler(kind: str, data: dict[str, Any]) -> None:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"time": time.time(), "event": kind, **data}, default=str) + "\n")

    return handler
