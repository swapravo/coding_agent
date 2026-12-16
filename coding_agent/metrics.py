"""The metrics of a run, read back from the local Langfuse (docs/OBSERVABILITY_PLAN.md).

    python -m coding_agent.metrics <run id> [--json] [--langfuse-env observability/langfuse/.env]

The run id is the name of the run's folder (the session id in Langfuse). The numbers follow the
plan's list: 1 model call timing, 2 tool calls, 3 tokens, 4 cost, 5 errors and retries, 6 turns and
stop reasons, 8 context size, 9 run outcome and wall-clock.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime
from typing import Any

from coding_agent import telemetry

FIELDS = "core,basic,time,model,usage,metadata,metrics"


def fetch_observations(config: telemetry.LangfuseConfig, session_id: str, limit: int = 1000) -> list[dict[str, Any]]:
    """All observations of a session, page by page (the v2 observations API is cursor-paginated)."""
    observations: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        query = {"sessionId": session_id, "fields": FIELDS, "expandMetadata": "true", "limit": str(limit)}
        if cursor:
            query["cursor"] = cursor
        request = urllib.request.Request(f"{config.host}/api/public/v2/observations?{urllib.parse.urlencode(query)}",
                                         headers={"Authorization": f"Basic {config.basic_auth()}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            page = json.load(response)
        observations += page.get("data", [])
        meta = page.get("meta") or {}
        cursor = meta.get("cursor") or meta.get("nextCursor")
        if not cursor or not page.get("data"):
            return observations


# ---- the numbers (pure) ---------------------------------------------------------------------


def _time(value: Any) -> float | None:
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def _num(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _meta(observation: dict[str, Any]) -> dict[str, Any]:
    meta = observation.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except ValueError:
            meta = {}
    return meta if isinstance(meta, dict) else {}


def _duration(observation: dict[str, Any]) -> float | None:
    start, end = _time(observation.get("startTime")), _time(observation.get("endTime"))
    return end - start if start is not None and end is not None else None


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def _cost(observation: dict[str, Any]) -> float:
    if observation.get("totalCost") is not None:
        return _num(observation["totalCost"])
    return _num((observation.get("costDetails") or {}).get("total"))


def summarize(observations: list[dict[str, Any]]) -> dict[str, Any]:
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in observations:
        by_type[str(o.get("type", "")).upper()].append(o)
    generations, tools, agents = by_type["GENERATION"], by_type["TOOL"], by_type["AGENT"]
    runs = [o for o in observations if o.get("name") == "run"]

    # 1. model call timing, by model (failed calls are counted in 5)
    model_calls: dict[str, Any] = {}
    ok = [g for g in generations if g.get("level") != "ERROR"]
    for model in sorted({str(g.get("model") or "?") for g in ok}):
        calls = [g for g in ok if str(g.get("model") or "?") == model]
        latency = [d for d in (_duration(g) for g in calls) if d is not None]
        ttft = [(_time(g["completionStartTime"]) or 0) - (_time(g["startTime"]) or 0)
                for g in calls if g.get("completionStartTime")]
        speed = [_num(_meta(g).get("output_tokens_per_second")) for g in calls if _meta(g).get("output_tokens_per_second")]
        model_calls[model] = {"calls": len(calls), "latency_p50_s": _pct(latency, 0.5), "latency_p95_s": _pct(latency, 0.95),
                              "ttft_p50_s": _pct(ttft, 0.5), "output_tokens_per_s_p50": _pct(speed, 0.5)}

    # 2. tool calls, by tool
    tool_stats: dict[str, Any] = {}
    for name in sorted({str(_meta(t).get("tool") or t.get("name")) for t in tools}):
        calls = [t for t in tools if str(_meta(t).get("tool") or t.get("name")) == name]
        outcomes = [str(_meta(t).get("outcome")) for t in calls]
        durations = [d for d in (_duration(t) for t in calls) if d is not None]
        tool_stats[name] = {"calls": len(calls), "errors": outcomes.count("error"), "blocked": outcomes.count("blocked"),
                            "repeated": sum(1 for t in calls if _num(_meta(t).get("repeated")) > 0),
                            "replayed": sum(1 for t in calls if str(_meta(t).get("replayed")).lower() == "true"),
                            "p50_ms": round((_pct(durations, 0.5) or 0) * 1000),
                            "max_result_chars": int(max((_num(_meta(t).get("result_chars")) for t in calls), default=0))}

    # 3, 4, 8. tokens, cost and context, by agent
    per_agent: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    cost_by_model: dict[str, float] = defaultdict(float)
    for g in generations:
        agent = str(_meta(g).get("agent") or "?")
        usage = g.get("usageDetails") or {}
        row = per_agent[agent]
        for key in ("input", "output", "cache_read_input_tokens", "cache_creation_input_tokens"):
            row[key] += _num(usage.get(key))
        row["cost_usd"] += _cost(g)
        row["max_context_tokens"] = max(row["max_context_tokens"], _num(_meta(g).get("context_tokens")))
        row["max_context_used"] = max(row["max_context_used"], _num(_meta(g).get("context_used")))
        cost_by_model[str(g.get("model") or "?")] += _cost(g)
    tokens = {}
    for agent, row in sorted(per_agent.items()):
        prompt = row["input"] + row["cache_read_input_tokens"] + row["cache_creation_input_tokens"]
        tokens[agent] = {"input": int(row["input"]), "output": int(row["output"]),
                         "cache_read": int(row["cache_read_input_tokens"]), "cache_write": int(row["cache_creation_input_tokens"]),
                         "cache_hit_ratio": round(row["cache_read_input_tokens"] / prompt, 3) if prompt else None,
                         "cost_usd": round(row["cost_usd"], 6),
                         "max_context_tokens": int(row["max_context_tokens"]),
                         "max_context_used": row["max_context_used"] or None}
    run_meta = _meta(runs[-1]) if runs else {}
    duration = _num(run_meta.get("duration_s")) or None
    total_cost = sum(_cost(g) for g in generations)

    # 5. errors and retries
    errors: dict[str, int] = defaultdict(int)
    for g in generations:
        if g.get("level") == "ERROR":
            errors[str(_meta(g).get("error_kind") or "unknown")] += 1
    retried = sum(1 for g in generations if _num(_meta(g).get("attempt"), 1) > 1)

    # 6. agents: turns and stop reasons, one row per attempt
    agent_rows = []
    for a in sorted(agents, key=lambda o: str(o.get("startTime"))):
        m = _meta(a)
        agent_rows.append({"agent": m.get("agent"), "attempt": int(_num(m.get("attempt"), 1)),
                           "status": m.get("agent_status") or m.get("status"), "turns": int(_num(m.get("turns"))),
                           "max_turns_hit": str(m.get("max_turns_hit")).lower() == "true",
                           "max_tokens_cuts": int(_num(m.get("max_tokens_cuts"))),
                           "stop_reasons": m.get("stop_reasons"), "duration_s": round(_duration(a) or 0, 1),
                           "error_kind": m.get("error_kind") or None})

    return {
        "1_model_calls": model_calls,
        "2_tools": tool_stats,
        "3_tokens_by_agent": tokens,
        "4_cost": {"total_usd": round(total_cost, 6), "by_model": {k: round(v, 6) for k, v in cost_by_model.items()},
                   "usd_per_minute": round(total_cost / (duration / 60), 6) if duration else None},
        "5_errors": {"model_errors_by_kind": dict(errors), "model_calls_after_a_retry": retried,
                     "paused_s": _num(run_meta.get("paused_s")) if run_meta else None},
        "6_agents": agent_rows,
        "9_run": {"status": run_meta.get("status"), "duration_s": duration,
                  "waiting_for_person_s": _num(run_meta.get("waiting_for_person_s")) if run_meta else None,
                  "agents": run_meta.get("agents"), "needs_attention": run_meta.get("needs_attention")},
    }


def render(report: dict[str, Any]) -> str:
    lines: list[str] = []

    def fmt(value: Any) -> str:
        if value is None:
            return "-"
        if isinstance(value, float):
            return f"{value:.4g}" if abs(value) < 10 else f"{value:.1f}"  # small costs keep their digits
        return str(value)

    def table(title: str, rows: dict[str, dict[str, Any]] | list[dict[str, Any]]) -> None:
        lines.append(f"\n{title}")
        items = list(rows.items()) if isinstance(rows, dict) else [(None, r) for r in rows]
        if not items:
            lines.append("  (none)")
            return
        columns = list(items[0][1].keys())
        header = ([""] if isinstance(rows, dict) else []) + columns
        body = [([str(k)] if isinstance(rows, dict) else []) + [fmt(r.get(c)) for c in columns] for k, r in items]
        widths = [max(len(str(row[i])) for row in [header] + body) for i in range(len(header))]
        for row in [header] + body:
            lines.append("  " + "  ".join(str(cell).ljust(w) for cell, w in zip(row, widths)))

    table("1. Model calls", report["1_model_calls"])
    table("2. Tool calls", report["2_tools"])
    table("3 and 8. Tokens, cost and context, by agent", report["3_tokens_by_agent"])
    cost = report["4_cost"]
    lines.append(f"\n4. Cost: {fmt(cost['total_usd'])} USD in all, {fmt(cost['usd_per_minute'])} USD a minute; "
                 + ", ".join(f"{m} {fmt(v)}" for m, v in cost["by_model"].items()))
    errors = report["5_errors"]
    lines.append(f"\n5. Errors: {dict(errors['model_errors_by_kind']) or 'none'}; model calls after a retry: "
                 f"{errors['model_calls_after_a_retry']}; paused for credits: {fmt(errors['paused_s'])} s")
    table("6. Agents (one row per attempt)", report["6_agents"])
    run = report["9_run"]
    lines.append(f"\n9. Run: {run['status']}, {fmt(run['duration_s'])} s; waiting for a person {fmt(run['waiting_for_person_s'])} s; "
                 f"agents {run['agents']}")
    return "\n".join(lines).strip() + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coding_agent.metrics", description=__doc__.splitlines()[0])
    parser.add_argument("run_id", help="the run's folder name (its Langfuse session id)")
    parser.add_argument("--langfuse-env", default=None, help="default: observability/langfuse/.env")
    parser.add_argument("--json", action="store_true", help="print the numbers as JSON")
    args = parser.parse_args(argv)
    config = telemetry.load_config(args.langfuse_env)
    if config is None:
        print("error: no Langfuse host and keys. Run observability/langfuse/setup.sh, or set LANGFUSE_HOST, "
              "LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY.", file=sys.stderr)
        return 2
    try:
        observations = fetch_observations(config, args.run_id)
    except OSError as error:
        print(f"error: cannot read from Langfuse at {config.host}: {error}", file=sys.stderr)
        return 2
    if not observations:
        print(f"No traces for run '{args.run_id}' yet. Langfuse can take a few seconds to show new spans.")
        return 1
    report = summarize(observations)
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
