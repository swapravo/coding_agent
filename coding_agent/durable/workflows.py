"""AgentWorkflow: the durable plan / act / observe loop of one agent (phase 4 of docs/TEMPORAL_PLAN.md).

The workflow keeps only an `AgentSummary` (the key of the latest state and a few numbers).
It decides the next step from the summary and runs that step as an activity:

  phase model  -> model_turn      (PLAN)
  phase tools  -> run_tool        (ACT, OBSERVE), one call at a time
  phase check  -> run_checks      (gates and required tools)

Rules:
- Out of credits: the agent does not fail. It pauses (no cost while it waits) until the
  signal `resume`, then it sends the same model turn again. The signal `stop` ends it.
- Other model errors that a retry cannot fix, or retries that ran out: the agent ends with
  `api_error`. Its saved state can continue in a new run.
- `stop`: the agent ends with `stopped` before its next step. A step that runs finishes first.
- After `continue_after_turns` model turns (or when Temporal suggests it), the workflow
  continues as new with the latest summary, so its history stays small.

Workflow code must be deterministic: no I/O, no time, no random numbers here. All of that is
in the activities.
"""

from __future__ import annotations

import asyncio
import dataclasses
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, ChildWorkflowError
from temporalio.exceptions import TimeoutError as ActivityTimeout

with workflow.unsafe.imports_passed_through():
    from coding_agent.durable import activities as acts

TASK_QUEUE = "coding-agents"
PAUSE_KINDS = {"out_of_credits"}  # model errors that pause the agent until `resume`


@dataclass
class AgentWorkflowInput:
    start: acts.StartAgentInput  # where the agent works, its task and PRDs
    options: acts.ModelOptions
    max_turns: int = 80
    continue_after_turns: int = 150  # model turns in one workflow run before continue-as-new
    model_retry_initial_seconds: float = 2.0  # first back-off of a retryable model error
    resume_from: acts.AgentSummary | None = None  # set by continue-as-new; then start_agent is not run again


@workflow.defn
class AgentWorkflow:
    def __init__(self) -> None:
        self._summary: acts.AgentSummary | None = None
        self._paused: str | None = None  # the error kind while the agent waits for `resume`
        self._resume = False
        self._stop = False
        self._start: acts.StartAgentInput | None = None

    # ---- signals and query ----

    @workflow.signal
    def resume(self) -> None:
        if self._paused:  # a resume that comes while the agent is not paused does nothing
            self._resume = True

    @workflow.signal
    def stop(self) -> None:
        self._stop = True

    @workflow.query
    def progress(self) -> dict[str, Any]:
        summary = dataclasses.asdict(self._summary) if self._summary else None
        return {"summary": summary, "paused": self._paused, "stop_requested": self._stop}

    # ---- the loop ----

    @workflow.run
    async def run(self, inp: AgentWorkflowInput) -> acts.AgentSummary:
        start = self._start = inp.start
        if inp.resume_from is not None:
            self._summary = inp.resume_from
            if self._summary.status != "running":  # a retry of an agent that stopped: continue its saved state
                self._summary = await workflow.execute_activity_method(
                    acts.AgentActivities.reopen_agent, self._ref(self._summary), **acts.ACTIVITY_OPTIONS["finish_agent"])
        else:
            self._summary = await workflow.execute_activity_method(
                acts.AgentActivities.start_agent, start, **acts.ACTIVITY_OPTIONS["start_agent"])
        model_options = {**acts.ACTIVITY_OPTIONS["model_turn"], "retry_policy": dataclasses.replace(
            acts.MODEL_RETRY, initial_interval=timedelta(seconds=inp.model_retry_initial_seconds))}
        turns_here = 0

        while self._summary.status == "running":
            summary = self._summary
            ref = self._ref(summary)
            if self._stop:
                await self._finish(ref, "stopped", "stopped by the user.")
                break
            if summary.phase == "model":
                if summary.turn >= inp.max_turns:
                    await self._finish(ref, "max_turns", f"reached the limit of {inp.max_turns} turns.")
                    break
                if turns_here >= inp.continue_after_turns or workflow.info().is_continue_as_new_suggested():
                    await self._event("continued", {"turn": summary.turn})
                    workflow.continue_as_new(dataclasses.replace(inp, resume_from=summary))
                try:
                    self._summary = await workflow.execute_activity_method(
                        acts.AgentActivities.model_turn, acts.ModelTurnInput(ref, inp.options, summary.spec_hash),
                        **model_options)
                    turns_here += 1
                except ActivityError as error:
                    kind, message = _cause(error)
                    if kind in PAUSE_KINDS:
                        await self._pause(kind, message)
                        continue  # the same turn again, or the stop above
                    await self._finish(ref, "api_error", message, kind)
                    break
            elif summary.phase == "tools":
                self._summary = await workflow.execute_activity_method(
                    acts.AgentActivities.run_tool, ref, **acts.ACTIVITY_OPTIONS["run_tool"])
            elif summary.phase == "check":
                self._summary = await workflow.execute_activity_method(
                    acts.AgentActivities.run_checks, ref, **acts.ACTIVITY_OPTIONS["run_checks"])
            else:
                raise ApplicationError(f"unknown phase '{summary.phase}'.", non_retryable=True)
        return self._summary

    # ---- helpers ----

    def _ref(self, summary: acts.AgentSummary) -> acts.AgentRef:
        start = self._start
        return acts.AgentRef(run_dir=start.run_dir, agent=start.agent, workspace=start.workspace,
                             state_key=summary.state_key, run_tests=start.run_tests)

    async def _pause(self, kind: str, message: str) -> None:
        self._paused = kind
        await self._event("paused", {"reason": kind, "error": message})
        await workflow.wait_condition(lambda: self._resume or self._stop)
        self._resume = False
        self._paused = None
        if not self._stop:
            await self._event("resumed", {"reason": kind})

    async def _finish(self, ref: acts.AgentRef, status: str, error: str, kind: str | None = None) -> None:
        self._summary = await workflow.execute_activity_method(
            acts.AgentActivities.finish_agent, acts.FinishInput(ref, status, error, kind),
            **acts.ACTIVITY_OPTIONS["finish_agent"])

    async def _event(self, kind: str, data: dict[str, Any]) -> None:
        start = self._start
        await workflow.execute_activity_method(
            acts.AgentActivities.emit_event, acts.EventInput(start.run_dir, start.agent, kind, data),
            **acts.ACTIVITY_OPTIONS["emit_event"])


def _cause(error: ActivityError) -> tuple[str, str]:
    """The error kind and message of a failed activity (after its retries)."""
    cause = error.cause
    if isinstance(cause, ApplicationError):
        return cause.type or "error", cause.message
    if isinstance(cause, ActivityTimeout):
        return "timeout", f"the model call timed out after its retries: {cause}"
    return "error", str(cause or error)


# ---- RunWorkflow: the whole flow for one request (phase 5) ------------------------------------

with workflow.unsafe.imports_passed_through():
    from coding_agent import loop as _loop
    from coding_agent.pipeline import MAX_REQUEST_CHARS, NO_QUESTIONS, STAGES, TASKS
    from coding_agent.prds import CODER_TASK

NOT_SKIPPABLE = {"product_architect"}  # every later agent needs the Product PRD


@dataclass
class RunInput:
    run_dir: str
    request: str
    options: acts.ModelOptions
    include_coder: bool = False
    max_turns: int = 25
    continue_after_turns: int = 150
    model_retry_initial_seconds: float = 2.0


@dataclass
class AgentRecord:
    status: str = "pending"  # pending | running | done | failed | skipped | stopped
    attempts: int = 0
    child_id: str | None = None  # the AgentWorkflow id of the last attempt
    summary: acts.AgentSummary | None = None
    artifact: str | None = None  # the key of the PRD artifact
    error: str | None = None


@dataclass
class RunOutcome:
    status: str  # done | stopped
    agents: dict[str, AgentRecord]


@workflow.defn
class RunWorkflow:
    """product_architect -> backend, frontend, data_modelling (children, at the same time) -> orchestrator -> coder.

    A failed agent does not end the run. The run waits (`needs_attention`) until each failed agent
    of the stage gets the signal `retry_agent(name)` or `skip_agent(name)`, or the run gets `stop`.
    A retry continues the agent's saved state when it can (api_error, max_turns); else it starts again.
    `resume` goes to every running agent (after credits were added); `stop` goes to every running agent.
    """

    def __init__(self) -> None:
        self._agents: dict[str, AgentRecord] = {}
        self._status = "running"  # running | needs_attention | done | stopped
        self._decisions: dict[str, str] = {}
        self._stop = False
        self._children: dict[str, Any] = {}
        self._run_dir = ""

    # ---- signals and query ----

    @workflow.signal
    async def resume(self) -> None:
        await self._signal_children(AgentWorkflow.resume)

    @workflow.signal
    async def stop(self) -> None:
        self._stop = True
        await self._signal_children(AgentWorkflow.stop)

    async def _signal_children(self, signal: Any) -> None:
        for handle in list(self._children.values()):
            try:
                await handle.signal(signal)
            except ApplicationError:  # the child ended in the meantime; there is nothing to signal
                pass

    @workflow.signal
    def retry_agent(self, name: str) -> None:
        if self._agents.get(name, AgentRecord()).status == "failed":
            self._decisions[name] = "retry"

    @workflow.signal
    def skip_agent(self, name: str) -> None:
        if name not in NOT_SKIPPABLE and self._agents.get(name, AgentRecord()).status == "failed":
            self._decisions[name] = "skip"

    @workflow.query
    def progress(self) -> dict[str, Any]:
        return {"status": self._status, "agents": {n: dataclasses.asdict(r) for n, r in self._agents.items()}}

    # ---- the flow ----

    @workflow.run
    async def run(self, inp: RunInput) -> RunOutcome:
        if not inp.request.strip() or len(inp.request) > MAX_REQUEST_CHARS:
            raise ApplicationError(f"the request must have 1 to {MAX_REQUEST_CHARS} characters.",
                                   type="bad_input", non_retryable=True)
        self._run_dir = inp.run_dir
        stages = [list(s) for s in STAGES] + ([["coder"]] if inp.include_coder else [])
        self._agents = {agent: AgentRecord() for stage in stages for agent in stage}

        for index, stage in enumerate(stages):
            pending = list(stage)
            while pending and not self._stop:
                await asyncio.gather(*(self._run_agent(inp, agent, index) for agent in pending))
                failed = [a for a in stage if self._agents[a].status == "failed"]
                if not failed or self._stop:
                    break
                self._status = "needs_attention"
                await self._event("run", "needs_attention", {"failed": failed})
                await workflow.wait_condition(lambda: self._stop or all(a in self._decisions for a in failed))
                self._status = "running"
                pending = []
                for agent in failed:
                    decision = self._decisions.pop(agent, None)
                    if decision == "retry":
                        pending.append(agent)
                    elif decision == "skip":
                        self._agents[agent].status = "skipped"
                        await self._event(agent, "stage", {"status": "skipped"})
            if self._stop or any(self._agents[a].status == "stopped" for a in stage):
                self._status = "stopped"
                break
        else:
            self._status = "done"
        await self._event("run", "run_done", {"status": self._status})
        return RunOutcome(status=self._status, agents=dict(self._agents))

    async def _run_agent(self, inp: RunInput, agent: str, stage_index: int) -> None:
        record = self._agents[agent]
        record.attempts += 1
        record.status, record.error = "running", None
        previous = record.summary if record.summary and record.summary.status in _loop.RESUMABLE else None
        max_turns = inp.max_turns
        if previous is not None and previous.status == "max_turns":
            max_turns = previous.turn + inp.max_turns  # a retry after the turn limit gets more turns
        start = acts.StartAgentInput(run_dir=inp.run_dir, agent=agent, workspace=self._workspace(inp, agent),
                                     task=self._task(inp, agent), prd_paths=[f"{inp.run_dir}/prds"] if stage_index else [])
        child = AgentWorkflowInput(start=start, options=inp.options, max_turns=max_turns,
                                   continue_after_turns=inp.continue_after_turns,
                                   model_retry_initial_seconds=inp.model_retry_initial_seconds, resume_from=previous)
        record.child_id = f"{workflow.info().workflow_id}--{agent}--{record.attempts}"
        await self._event(agent, "stage", {"status": "running", "attempt": record.attempts, "child": record.child_id})
        try:
            handle = await workflow.start_child_workflow(AgentWorkflow.run, child, id=record.child_id)
            self._children[agent] = handle
            if self._stop:  # the stop came while the child started
                await self._signal_children(AgentWorkflow.stop)
            summary = await handle
        except ChildWorkflowError as error:
            record.status, record.error = "failed", str(error.cause or error)
            await self._event(agent, "stage", {"status": "failed", "error": record.error})
            return
        finally:
            self._children.pop(agent, None)
        record.summary = summary
        if summary.status == "done":
            ref = acts.AgentRef(run_dir=inp.run_dir, agent=agent, workspace=start.workspace, state_key=summary.state_key)
            record.artifact = await workflow.execute_activity_method(
                acts.AgentActivities.collect_prd, acts.PrdInput(ref), **acts.ACTIVITY_OPTIONS["save_artifact"])
            record.status = "done"
        elif summary.status == "stopped":
            record.status = "stopped"
        else:
            record.status, record.error = "failed", summary.error or summary.status
        await self._event(agent, "stage", {"status": record.status, "error": record.error})

    def _workspace(self, inp: RunInput, agent: str) -> str:
        return f"{inp.run_dir}/app" if agent == "coder" else f"{inp.run_dir}/work/{agent}"

    def _task(self, inp: RunInput, agent: str) -> str:
        if agent == "coder":
            return CODER_TASK
        task = TASKS[agent].format(request=inp.request.strip()) + NO_QUESTIONS
        skipped = [a for a, r in self._agents.items() if r.status == "skipped"]
        if agent == "orchestrator" and skipped:
            task += ("\n\nThe PRD of these agents is missing, because the user chose to continue without it: "
                     + ", ".join(skipped) + ". Record each missing PRD as a conflict in the Reconciliation PRD.")
        return task

    async def _event(self, agent: str, kind: str, data: dict[str, Any]) -> None:
        await workflow.execute_activity_method(
            acts.AgentActivities.emit_event, acts.EventInput(self._run_dir, agent, kind, data),
            **acts.ACTIVITY_OPTIONS["emit_event"])
