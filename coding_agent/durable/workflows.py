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

import dataclasses
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError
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
        else:
            self._summary = await workflow.execute_activity_method(
                acts.AgentActivities.start_agent, start, **acts.ACTIVITY_OPTIONS["start_agent"])
        model_options = {**acts.ACTIVITY_OPTIONS["model_turn"], "retry_policy": dataclasses.replace(
            acts.MODEL_RETRY, initial_interval=timedelta(seconds=inp.model_retry_initial_seconds))}
        turns_here = 0

        while self._summary.status == "running":
            summary = self._summary
            ref = acts.AgentRef(run_dir=start.run_dir, agent=start.agent, workspace=start.workspace,
                                state_key=summary.state_key, run_tests=start.run_tests)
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
