# Observability plan: OpenTelemetry and Langfuse

Status: plan only. Nothing is instrumented yet.

## Trace shape

One trace per run. OpenTelemetry spans, sent over OTLP to Langfuse (Langfuse takes OTLP directly, so one set of instrumentation feeds both).

```
run (RunWorkflow)                       run_id, request size, include_coder
└─ agent (AgentWorkflow)                agent, attempt, model, provider, spec_hash
   ├─ model_turn  → Langfuse generation gen_ai.* attributes, usage, cost, stop_reason
   ├─ tool:<name>                       args size, result size, ok/error/blocked
   └─ checks                            gate round, problems
```

Attributes on every span: `run_id`, `agent`, `model`, `provider`, `spec_hash` (prompt version), `attempt`.

## Metrics (what to watch)

| # | Metric | Where it comes from today | Why |
|---|---|---|---|
| 1 | **Model call timing**: time to first token, total duration, output tokens per second | `model_turn` (stream start, first delta, end) | Slow provider or model; the biggest part of run time |
| 2 | **Tool calls**: count, duration and error rate per tool; blocked calls (`.env`, `.git`); the same call repeated | `run_tool`, `run_tool_once` | Loops, broken tools, an agent trying to leave its sandbox |
| 3 | **Tokens**: input, output, cache read, cache write, per turn, agent and run; cache hit ratio | `AgentState.usage`, `turn` events | The main cost driver; a low cache hit ratio is wasted money |
| 4 | **Cost**: USD per run, agent and model; spend rate | OpenRouter usage cost, or Langfuse model prices | Budget per run, and a warning before credits run out (the 402 that started the Temporal work) |
| 5 | **Errors and retries by kind**: out_of_credits, rate_limited, unavailable, bad_request, refusal; Temporal attempts; time spent paused | `error_kind`, `retry`, `paused`, `api_error` events | Tells a provider problem from a bug; shows time lost to retries |
| 6 | **Turns and stop reasons**: turns to finish, `max_turns` hits, `max_tokens` cut-offs | `turn` and `done` events | An agent that cannot finish, or output cut off |
| 7 | **Quality gate**: gate rounds per agent, problems found, PRD check failures; for the coder, tests passed and AST check failures | `gate`, `output` events, `run_checks` | Which agent or prompt produces work that fails the checks; becomes Langfuse scores |
| 8 | **Context size**: input tokens per turn against the model's window; tool result sizes | `usage.input_tokens` per turn | Predicts cost growth and context overflow late in a run |
| 9 | **Run outcome and wall-clock**: run duration, time per stage, success / needs_attention / skipped rate, time waiting for a person | `stage`, `needs_attention`, `run_done` events | End-to-end health, and where the slow stage is |
| 10 | **Prompt and model comparison**: all of the above grouped by `spec_hash` and model | `spec_hash` | Shows whether a prompt or model change made runs better or worse |

## Open decisions

1. Langfuse Cloud or self-hosted (Docker). Traces hold prompts, PRDs and code, so self-hosted keeps them on this computer.
2. Whether full prompt and response text goes into traces, or only sizes and hashes.
3. Instrumentation point: Temporal activities (`coding_agent/durable/activities.py`) for the durable engine, with the same spans in `loop.py` so the local engine and the CLI are covered too.
