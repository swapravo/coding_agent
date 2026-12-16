"""Phase 0 check: one workflow with one activity, on a Temporal server.

Start the server (state in a file, local address only):
  temporal server start-dev --ip 127.0.0.1 --db-filename .temporal/dev.db
Then:
  python -m coding_agent.durable.hello
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from datetime import timedelta

from temporalio import activity, workflow
from temporalio.client import Client
from temporalio.worker import Worker

from coding_agent.durable import DEFAULT_ADDRESS  # absolute: the workflow sandbox imports this file again

TASK_QUEUE = "coding-agent-hello"


@activity.defn
async def greet(name: str) -> str:
    return f"Hello, {name}. The worker ran this activity."


@workflow.defn
class HelloWorkflow:
    @workflow.run
    async def run(self, name: str) -> str:
        return await workflow.execute_activity(greet, name, start_to_close_timeout=timedelta(seconds=10))


async def run_hello(client: Client, name: str = "coding agent") -> str:
    async with Worker(client, task_queue=TASK_QUEUE, workflows=[HelloWorkflow], activities=[greet]):
        return await client.execute_workflow(HelloWorkflow.run, name, id=f"hello-{uuid.uuid4()}", task_queue=TASK_QUEUE)


async def _main(address: str) -> None:
    client = await Client.connect(address)
    print(await run_hello(client))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one hello-world workflow on a Temporal server.")
    parser.add_argument("--address", default=DEFAULT_ADDRESS)
    asyncio.run(_main(parser.parse_args().address))


if __name__ == "__main__":
    main()
