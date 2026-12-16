"""The Temporal worker: it runs the agent workflows and activities (phase 6 of docs/TEMPORAL_PLAN.md).

    temporal server start-dev --ip 127.0.0.1 --db-filename .temporal/dev.db   # once, in its own terminal
    python -m coding_agent.worker --provider openrouter --env-file .env
    python -m coding_agent.web --engine temporal                                 # the page starts runs here

The worker holds the API keys; the workflows and the web server never see them. You can stop
the worker at any time (Ctrl-C, a crash, a closed laptop) and start it again: the runs continue
from their last finished step.
"""

from __future__ import annotations

import argparse
import asyncio
import signal
from typing import Any

import anthropic

from . import providers, telemetry
from .durable import DEFAULT_ADDRESS
from .durable.activities import AgentActivities, make_worker
from .durable.workflows import TASK_QUEUE, AgentWorkflow, RunWorkflow


def model_clients(names: list[str], env_file: str | None) -> dict[str, Any]:
    """One model client per provider name. Raises ProviderError if a key is missing."""
    clients: dict[str, Any] = {}
    for name in names:
        clients[name] = providers.make_client(name, env_file) or anthropic.Anthropic()
    return clients


async def serve(address: str, task_queue: str, clients: dict[str, Any], max_concurrent: int) -> None:
    from temporalio.client import Client

    client = await Client.connect(address)
    worker = make_worker(client, task_queue, AgentActivities(clients), workflows=[RunWorkflow, AgentWorkflow],
                         max_concurrent=max_concurrent)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with worker:
        print(f"Worker is running: {address}, task queue '{task_queue}', providers {', '.join(clients)}. Ctrl-C stops it.",
              flush=True)
        await stop.wait()
    print("Worker stopped. Runs wait on the server until a worker starts again.", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coding_agent.worker", description="Run the agent workflows and activities.")
    parser.add_argument("--address", default=DEFAULT_ADDRESS)
    parser.add_argument("--task-queue", default=TASK_QUEUE)
    parser.add_argument("--provider", nargs="+", default=["openrouter"], choices=["anthropic", "openrouter"],
                        help="The providers that this worker can call.")
    parser.add_argument("--env-file", default=None, help="Read the provider key from this file if it is not in the environment.")
    parser.add_argument("--max-concurrent", type=int, default=8, help="Activities that run at the same time.")
    parser.add_argument("--langfuse-env", default=None,
                        help="Langfuse host and keys (default: observability/langfuse/.env, if it exists).")
    parser.add_argument("--no-telemetry", action="store_true", help="Do not send traces to Langfuse.")
    args = parser.parse_args(argv)
    try:
        clients = model_clients(args.provider, args.env_file)
    except providers.ProviderError as error:
        print(f"error: {error}")
        return 2
    tracing = not args.no_telemetry and telemetry.setup("coding-agent-worker", args.langfuse_env)
    print(f"Traces: {'Langfuse at ' + telemetry.load_config(args.langfuse_env).host if tracing else 'off'}.", flush=True)
    try:
        asyncio.run(serve(args.address, args.task_queue, clients, args.max_concurrent))
    except RuntimeError as error:  # no server at the address
        print(f"error: {error}\nStart the server first: temporal server start-dev --ip 127.0.0.1 --db-filename .temporal/dev.db")
        return 2
    finally:
        telemetry.shutdown()  # send the spans in the buffer
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
