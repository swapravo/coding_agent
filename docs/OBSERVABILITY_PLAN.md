# Observability: OpenTelemetry and Langfuse

Status: metrics 1–6, 8 and 9 are built and checked in a live run. Metrics 7 (quality gate) and 10 (prompt and model comparison) are not built, by the user's choice.

## How to run

```bash
observability/langfuse/setup.sh            # once: random secrets, API keys and the sign-in, in observability/langfuse/.env
docker compose -f observability/langfuse/docker-compose.yml --env-file observability/langfuse/.env up -d
```

- Langfuse: http://localhost:3000. Sign in with `LANGFUSE_INIT_USER_EMAIL` and `LANGFUSE_INIT_USER_PASSWORD` from `observability/langfuse/.env`.
- The worker, the CLI and the local web engine find `observability/langfuse/.env` and send traces. The worker prints `Traces: Langfuse at ...` when it starts. `--no-telemetry` turns this off. Without the file, or without Langfuse running, nothing changes: spans are not made, or the export fails quietly.
- The numbers of one run, read back from Langfuse:

```bash
.venv/bin/python -m coding_agent.metrics <run id> [--json]
```

The run id is the run's folder name. In Langfuse it is the session id; the trace id is fixed for each run (`telemetry.trace_url`).

## What runs where

| Part | File |
|---|---|
| Langfuse (web, worker, Postgres, ClickHouse, Redis, MinIO), published only on 127.0.0.1:3000, Langfuse usage telemetry off | `observability/langfuse/docker-compose.yml` |
| Spans and their attributes | `coding_agent/telemetry.py` |
| Model call and tool call spans (both engines) | `loop.model_turn`, `loop.run_tool_once` |
| Agent span: local engine and CLI | `loop.run_agent` |
| Run span: local engine | `pipeline.run_pipeline` |
| Agent and run spans: durable engine, written from the event log when they end | `activities.emit_event` → `telemetry.agent_attempt_span`, `telemetry.run_span` |
| The report | `coding_agent/metrics.py` |

## Trace shape

One trace per run, sent over OTLP/HTTP to `<host>/api/public/otel/v1/traces`.

```
run                         status, duration, waiting for a person, paused, agent statuses     (9)
├─ waiting for a person     one span per needs_attention, until Retry or Skip                   (9)
├─ paused: no credits       one span per pause, until Resume                                    (5, 9)
└─ agent <name>             one span per attempt: status, turns, stop reasons, max_tokens cuts  (6)
   ├─ model_turn            Langfuse generation: latency, time to first token, tokens, cost,
   │                        context tokens and share of the window, error kind, attempt        (1, 3, 4, 5, 8)
   └─ tool <name>           outcome ok / error / blocked, repeated, replayed, input and result size (2, 8)
```

In the durable engine each step is a Temporal activity, maybe on another worker and after a crash. So the run and agent spans have fixed ids, made from the RunWorkflow id and the agent attempt's workflow id (`<run>--<agent>--<attempt>`). Every step finds its parent from `activity.info().workflow_id`, with no shared memory. The run span is written once when the first agent starts (so the trace exists during the run) and again at the end, with its real end.

Every span carries the trace attributes (`langfuse.session.id`, trace name, tags), because Langfuse filters only on values that every span has. Values that the report reads are `langfuse.observation.metadata.*`.

## Metrics

| # | Metric | Built from | Status |
|---|---|---|---|
| 1 | **Model call timing**: latency, time to first token, output tokens per second | the generation span: start, first streamed piece, end | built |
| 2 | **Tool calls**: count, duration, errors, blocked calls (`.env`, `.git`), the same call repeated, replayed from the ledger | the tool span | built |
| 3 | **Tokens**: input, output, cache read, cache write; cache hit ratio | `usage_details` of each generation | built |
| 4 | **Cost**: USD per run, agent and model; USD a minute | `cost_details`: the provider's cost if it sends one, else OpenRouter's public price list | built |
| 5 | **Errors and retries by kind**: failed calls by `error_kind`, calls after a Temporal retry, time paused | error generations, `attempt`, paused spans | built |
| 6 | **Turns and stop reasons**: turns, `max_turns` hits, `max_tokens` cut-offs | the agent span | built |
| 7 | **Quality gate** | | not built |
| 8 | **Context size**: context tokens per call, share of the model's window, tool result sizes | generation and tool spans; the window from OpenRouter's model list | built |
| 9 | **Run outcome and wall-clock**: status, duration, time per agent, waiting for a person, agent statuses | the run and agent spans | built |
| 10 | **Prompt and model comparison** | | not built |

## Decisions

- Self-hosted Langfuse in Docker (the user's choice): prompts, PRDs and code stay on this computer.
- No prompt or response text in spans: only sizes, counts, times, tokens and costs. `CODING_AGENT_TRACE_CONTENT=1` adds the text of each model reply (up to 4,000 characters). Each turn sends the whole conversation, so full inputs would be stored again on every turn.
- OpenRouter's Anthropic-compatible API sends no cost, so the cost comes from OpenRouter's public model list (prices per token and context length), read once per worker.
