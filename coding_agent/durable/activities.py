"""Temporal activities for one agent (phase 3 of docs/TEMPORAL_PLAN.md).

Each activity does one step of `coding_agent.loop` on a state in the run store:
it loads the state by its key, does the step, saves the new state under a new key, and
returns a small `AgentSummary`. The workflow keeps only the summary (the "claim check"
pattern), so the message list never goes into the Temporal history.

  start_agent    make the first state (task + PRDs), and the hash of the agent's prompt and tools
  model_turn     one model call (PLAN); the text streams to the event log; API errors are typed
  run_tool       the next pending tool call (ACT, OBSERVE); file changes go through the ledger
  run_checks     the gates and the required-tools check at the end of a turn
  finish_agent   end the agent with a status that the workflow chose (max_turns, stopped)
  save_artifact  copy files of the workspace into a new version of an artifact
  emit_event     write an event of the workflow (stage, paused, ...) to the event log
  reopen_agent   make a stopped state (api_error, stopped, max_turns) ready to run again
  collect_prd    copy the PRD of a finished agent to <run>/prds/ and store it as an artifact

The activities are synchronous (the SDK and the tools are synchronous), so the worker runs
them in a thread pool (see `make_worker`). API keys never go into an activity input: the
worker makes the model clients.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from temporalio import activity
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from coding_agent import loop, telemetry
from coding_agent.agents import AgentSpec, ArchitectureError, get_agent
from coding_agent.design_library import DesignLibraryError
from coding_agent.durable.events import EventLog
from coding_agent.prds import PrdError, build_user_message
from coding_agent.store import RunStore, StoreError
from coding_agent.tools.paths import use_workspace

HEARTBEAT_EVERY = 10.0  # seconds; a model can think for minutes without any streamed text

# Error types that a retry cannot fix. The workflow handles them (phase 4): out_of_credits pauses the
# agent until a `resume` signal; the others end the agent.
NON_RETRYABLE = ["out_of_credits", "auth_failed", "bad_request", "prompt_changed", "prd_error",
                 "config_error", "wrong_step", "store_error"]

MODEL_RETRY = RetryPolicy(initial_interval=timedelta(seconds=2), backoff_coefficient=2.0,
                          maximum_interval=timedelta(minutes=2), maximum_attempts=0,  # 0: no limit; the timeout below ends it
                          non_retryable_error_types=NON_RETRYABLE)
STEP_RETRY = RetryPolicy(initial_interval=timedelta(seconds=1), maximum_interval=timedelta(seconds=30),
                         maximum_attempts=3, non_retryable_error_types=NON_RETRYABLE)

# The options that the workflow uses for each activity (keyword arguments of workflow.execute_activity).
ACTIVITY_OPTIONS: dict[str, dict[str, Any]] = {
    "start_agent": {"start_to_close_timeout": timedelta(minutes=1), "retry_policy": STEP_RETRY},
    "model_turn": {"start_to_close_timeout": timedelta(minutes=30), "schedule_to_close_timeout": timedelta(hours=2),
                   "heartbeat_timeout": timedelta(seconds=60), "retry_policy": MODEL_RETRY},
    # run_tests can take minutes; it is one tool call, and it has its own time limit inside the tool.
    "run_tool": {"start_to_close_timeout": timedelta(minutes=15), "heartbeat_timeout": timedelta(seconds=60),
                 "retry_policy": STEP_RETRY},
    "run_checks": {"start_to_close_timeout": timedelta(minutes=5), "retry_policy": STEP_RETRY},
    "finish_agent": {"start_to_close_timeout": timedelta(minutes=1), "retry_policy": STEP_RETRY},
    "save_artifact": {"start_to_close_timeout": timedelta(minutes=1), "retry_policy": STEP_RETRY},
    "emit_event": {"start_to_close_timeout": timedelta(seconds=30), "retry_policy": STEP_RETRY},
}


# ---- inputs and outputs (dataclasses: Temporal's default converter handles them) ---------------


@dataclass
class AgentRef:
    """Which state of which agent. `workspace` is the folder where the agent's tools work."""

    run_dir: str
    agent: str
    workspace: str
    state_key: str
    run_tests: bool = False


@dataclass
class ModelOptions:
    provider: str = "anthropic"  # the name of a client that the worker has
    model: str = loop.DEFAULT_MODEL
    effort: str = "high"
    max_tokens: int = loop.DEFAULT_MAX_TOKENS
    compat: bool = False


@dataclass
class StartAgentInput:
    run_dir: str
    agent: str
    workspace: str
    task: str
    prd_paths: list[str] = field(default_factory=list)
    run_tests: bool = False


@dataclass
class ModelTurnInput:
    ref: AgentRef
    options: ModelOptions
    spec_hash: str  # from start_agent: a resumed run must use the same prompt and tools


@dataclass
class FinishInput:
    ref: AgentRef
    status: str  # max_turns | stopped | api_error
    error: str
    error_kind: str | None = None  # for api_error


@dataclass
class ArtifactInput:
    run_dir: str
    name: str
    workspace: str
    paths: list[str]


@dataclass
class EventInput:
    run_dir: str
    agent: str
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class PrdInput:
    ref: AgentRef


@dataclass
class AgentSummary:
    """The small part of an AgentState that the workflow keeps."""

    state_key: str
    agent: str
    phase: str
    status: str
    turn: int
    pending_calls: int
    gate_rounds: int
    usage: dict[str, int]
    files_written: list[str]
    spec_hash: str
    error: str | None = None
    error_kind: str | None = None


def summarize(key: str, state: loop.AgentState, spec_hash: str) -> AgentSummary:
    return AgentSummary(state_key=key, agent=state.agent, phase=state.phase, status=state.status, turn=state.turn,
                        pending_calls=len(state.pending_calls), gate_rounds=state.gate_rounds, usage=dict(state.usage),
                        files_written=list(state.written), spec_hash=spec_hash, error=state.error,
                        error_kind=state.error_kind)


def spec_hash(spec: AgentSpec) -> str:
    """A hash of what the model sees from the agent: the system prompt and the tool definitions."""
    data = json.dumps({"system": spec.system_prompt, "tools": spec.definitions()}, sort_keys=True, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]


# ---- helpers -------------------------------------------------------------------------------


@contextmanager
def heartbeating(every: float = HEARTBEAT_EVERY) -> Iterator[None]:
    """Send a heartbeat every few seconds while the block runs, so a dead worker is found fast."""
    stop = threading.Event()
    context = contextvars.copy_context()  # the activity context is in a context variable

    def beat() -> None:
        while not stop.wait(every):
            context.run(activity.heartbeat)

    thread = threading.Thread(target=beat, name="heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=every)


def _trace_scope(ref: AgentRef, provider: str = "", model: str = "") -> Any:
    """The spans of this step go under the span of the agent attempt (fixed ids from the workflow ids)."""
    info = activity.info()
    agent_key = info.workflow_id  # <run workflow id>--<agent>--<attempt>, or a lone AgentWorkflow's id
    run_key = agent_key.split("--", 1)[0]
    scope = telemetry.Scope(run_id=Path(ref.run_dir).name, agent=ref.agent, model=model, provider=provider,
                            attempt=info.attempt)
    return telemetry.agent_scope(scope, run_key=run_key, agent_key=agent_key)


def _trace_event(inp: EventInput) -> None:
    """Spans that the event log ends: an agent attempt (stage done/failed/stopped) and the run."""
    run_key = activity.info().workflow_id
    status = str(inp.data.get("status", ""))
    if inp.kind == "stage" and status == "running":
        telemetry.run_span(inp.run_dir, run_key, "running", final=False)  # so the trace exists while it runs
    elif inp.kind == "stage" and status in ("done", "failed", "stopped"):
        telemetry.agent_attempt_span(inp.run_dir, run_key, inp.agent, status, inp.data.get("error"))
    elif inp.kind == "run_done":
        telemetry.run_span(inp.run_dir, run_key, status or "done")


def _fail(kind: str, message: str) -> ApplicationError:
    return ApplicationError(message, type=kind, non_retryable=kind in NON_RETRYABLE)


class AgentActivities:
    """The activities of the agents. `clients` gives the model client for a provider name."""

    def __init__(self, clients: Mapping[str, Any] | Callable[[str], Any]) -> None:
        self._clients = clients

    def all(self) -> list[Callable[..., Any]]:
        return [self.start_agent, self.model_turn, self.run_tool, self.run_checks, self.finish_agent,
                self.save_artifact, self.emit_event, self.reopen_agent, self.collect_prd]

    # ---- shared ----

    def _client(self, provider: str) -> Any:
        try:
            return self._clients(provider) if callable(self._clients) else self._clients[provider]
        except KeyError:
            raise _fail("config_error", f"the worker has no model client for provider '{provider}'.") from None

    @staticmethod
    def _spec(agent: str, run_tests: bool) -> AgentSpec:
        try:
            return get_agent(agent, run_tests=run_tests)
        except (ValueError, DesignLibraryError, ArchitectureError) as error:
            raise _fail("config_error", f"cannot load agent '{agent}': {error}") from error

    @staticmethod
    def _load(ref: AgentRef, expected: str, max_turns: int = 1 << 30) -> tuple[RunStore, loop.AgentState]:
        store = RunStore(ref.run_dir)
        try:
            state = store.get_state(ref.state_key)
        except (OSError, ValueError, StoreError) as error:
            raise _fail("store_error", f"cannot load state '{ref.state_key}': {error}") from error
        if state.agent != ref.agent:
            raise _fail("wrong_step", f"state '{ref.state_key}' is for agent '{state.agent}', not '{ref.agent}'.")
        action = loop.next_action(state, max_turns)
        if action != expected:
            raise _fail("wrong_step", f"the next step of state '{ref.state_key}' is '{action}', not '{expected}'.")
        return store, state

    @staticmethod
    def _events(run_dir: str, agent: str, name: str) -> Callable[[str, dict[str, Any]], None]:
        log = EventLog(run_dir)
        attempt = activity.info().attempt
        if attempt > 1:  # the page shows that the step started again (and that streamed text repeats)
            log.append(agent, "retry", {"activity": name, "attempt": attempt})

        def emit(kind: str, data: dict[str, Any]) -> None:
            log.append(agent, kind, data)
            if kind == "delta":
                activity.heartbeat()

        return emit

    # ---- activities ----

    @activity.defn(name="start_agent")
    def start_agent(self, inp: StartAgentInput) -> AgentSummary:
        spec = self._spec(inp.agent, inp.run_tests)
        try:
            message = build_user_message(inp.task, inp.prd_paths)  # checks the size cap of the PRDs
        except PrdError as error:
            raise _fail("prd_error", str(error)) from error
        Path(inp.workspace).mkdir(parents=True, exist_ok=True)
        state = loop.new_state(spec, message)
        key = RunStore(inp.run_dir).put_state(inp.agent, state)
        digest = spec_hash(spec)
        EventLog(inp.run_dir).append(inp.agent, "start", {"workspace": inp.workspace, "spec_hash": digest})
        return summarize(key, state, digest)

    @activity.defn(name="model_turn")
    def model_turn(self, inp: ModelTurnInput) -> AgentSummary:
        ref, options = inp.ref, inp.options
        spec = self._spec(ref.agent, ref.run_tests)
        if spec_hash(spec) != inp.spec_hash:
            raise _fail("prompt_changed", f"the prompt or the tools of agent '{ref.agent}' changed since the run started.")
        store, state = self._load(ref, "model_turn")
        emit = self._events(ref.run_dir, ref.agent, "model_turn")
        config = loop.model_config(spec, client=self._client(options.provider), model=options.model,
                                   effort=options.effort, max_tokens=options.max_tokens, compat=options.compat)
        try:
            with heartbeating(), _trace_scope(ref, options.provider, options.model):
                turn = loop.model_turn(state, config, emit)
        except loop.ModelError as error:
            emit("api_error", {"error": error.message, "error_kind": error.kind, "attempt": activity.info().attempt})
            raise ApplicationError(error.message, {"status_code": error.status_code}, type=error.kind,
                                   non_retryable=not error.retryable) from error
        for kind, data in loop.apply_turn(state, turn):
            emit(kind, data)
        return summarize(store.put_state(ref.agent, state), state, inp.spec_hash)

    @activity.defn(name="run_tool")
    def run_tool(self, ref: AgentRef) -> AgentSummary:
        spec = self._spec(ref.agent, ref.run_tests)
        store, state = self._load(ref, "run_tool")
        emit = self._events(ref.run_dir, ref.agent, "run_tool")
        call = state.pending_calls[0]
        kind, data = loop.act_event(state, call)
        emit(kind, data)  # ACT
        started = time.monotonic()
        with use_workspace(ref.workspace), heartbeating(), _trace_scope(ref):
            outcome = loop.run_tool_once(spec, state, call, loop.tool_schemas(spec), store.ledger(ref.agent))
        ms = int((time.monotonic() - started) * 1000)
        for kind, data in loop.apply_tool_result(state, call, outcome, ms):  # OBSERVE
            emit(kind, data)
        return summarize(store.put_state(ref.agent, state), state, spec_hash(spec))

    @activity.defn(name="run_checks")
    def run_checks(self, ref: AgentRef) -> AgentSummary:
        spec = self._spec(ref.agent, ref.run_tests)
        store, state = self._load(ref, "check")
        emit = self._events(ref.run_dir, ref.agent, "run_checks")
        with use_workspace(ref.workspace) as root:
            events = loop.apply_checks(state, spec, loop.run_checks(spec, state, root))
            loop.write_report(spec, state, root)
        if state.status == "done" and state.final_text:  # the page shows the final message of each agent
            events.insert(0, ("output", {"text": state.final_text[:30000]}))
        for kind, data in events:
            emit(kind, data)
        return summarize(store.put_state(ref.agent, state), state, spec_hash(spec))

    @activity.defn(name="finish_agent")
    def finish_agent(self, inp: FinishInput) -> AgentSummary:
        if inp.status not in loop.RESUMABLE:
            raise _fail("wrong_step", f"finish_agent cannot set status '{inp.status}'.")
        store = RunStore(inp.ref.run_dir)
        try:
            state = store.get_state(inp.ref.state_key)
        except (OSError, ValueError, StoreError) as error:
            raise _fail("store_error", f"cannot load state '{inp.ref.state_key}': {error}") from error
        emit = self._events(inp.ref.run_dir, inp.ref.agent, "finish_agent")
        for kind, data in loop.finish(state, inp.status, inp.error, inp.error_kind):
            emit(kind, data)
        spec = self._spec(inp.ref.agent, inp.ref.run_tests)
        return summarize(store.put_state(inp.ref.agent, state), state, spec_hash(spec))

    @activity.defn(name="save_artifact")
    def save_artifact(self, inp: ArtifactInput) -> str:
        root = Path(inp.workspace).resolve()
        files: dict[str, str] = {}
        for relative in inp.paths:
            path = (root / relative).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise _fail("store_error", f"'{relative}' is not a file in the workspace.")
            files[relative] = path.read_text(encoding="utf-8")
        try:
            return RunStore(inp.run_dir).put_artifact(inp.name, files)
        except StoreError as error:
            raise _fail("store_error", str(error)) from error

    @activity.defn(name="emit_event")
    def emit_event(self, inp: EventInput) -> None:
        EventLog(inp.run_dir).append(inp.agent, inp.kind, inp.data)
        telemetry.quietly(_trace_event, inp)


    @activity.defn(name="reopen_agent")
    def reopen_agent(self, ref: AgentRef) -> AgentSummary:
        store = RunStore(ref.run_dir)
        try:
            state = store.get_state(ref.state_key)
            loop.resume(state)
        except (OSError, ValueError, StoreError) as error:
            raise _fail("wrong_step", f"state '{ref.state_key}' cannot continue: {error}") from error
        EventLog(ref.run_dir).append(ref.agent, "reopened", {"turn": state.turn})
        spec = self._spec(ref.agent, ref.run_tests)
        return summarize(store.put_state(ref.agent, state), state, spec_hash(spec))

    @activity.defn(name="collect_prd")
    def collect_prd(self, inp: PrdInput) -> str | None:
        """Copy the PRD of a finished agent to <run>/prds/ (for the next agents) and to a new artifact version."""
        from coding_agent.pipeline import PRD_FILE, save_prd

        ref = inp.ref
        if ref.agent not in PRD_FILE:
            return None
        store = RunStore(ref.run_dir)
        try:
            state = store.get_state(ref.state_key)
        except (OSError, ValueError, StoreError) as error:
            raise _fail("store_error", f"cannot load state '{ref.state_key}': {error}") from error
        if state.status != "done":
            raise _fail("wrong_step", f"agent '{ref.agent}' is not done (status '{state.status}').")
        prds = Path(ref.run_dir) / "prds"
        prds.mkdir(parents=True, exist_ok=True)
        save_prd(ref.agent, loop.result_of(state), Path(ref.workspace), prds)
        base = PRD_FILE[ref.agent].removesuffix(".md")
        files: dict[str, str] = {}
        if (prds / base).is_dir():
            files = {p.relative_to(prds / base).as_posix(): p.read_text(encoding="utf-8")
                     for p in sorted((prds / base).rglob("*.md"))}
        elif (prds / PRD_FILE[ref.agent]).is_file():
            files = {PRD_FILE[ref.agent]: (prds / PRD_FILE[ref.agent]).read_text(encoding="utf-8")}
        if not files:
            return None
        key = store.put_artifact(base, files)
        EventLog(ref.run_dir).append(ref.agent, "artifact", {"key": key, "files": sorted(files)})
        return key


def make_worker(client: Any, task_queue: str, activities: AgentActivities, workflows: list[Any] | None = None,
                max_concurrent: int = 8, **worker_options: Any) -> Any:
    """A worker that runs the agent activities in a thread pool."""
    from temporalio.worker import Worker

    return Worker(client, task_queue=task_queue, workflows=workflows or [], activities=activities.all(),
                  activity_executor=ThreadPoolExecutor(max_workers=max_concurrent),
                  max_concurrent_activities=max_concurrent, **worker_options)
