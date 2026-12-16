"""Phase 0 check: a hello-world workflow on a short-lived local Temporal dev server.

The test uses the `temporal` CLI that is installed on this computer (it downloads nothing).
It is skipped when the CLI is not on PATH.
"""

import asyncio
import shutil

import pytest

pytest.importorskip("temporalio")

from temporalio.testing import WorkflowEnvironment  # noqa: E402

from coding_agent.durable.hello import run_hello  # noqa: E402

TEMPORAL = shutil.which("temporal")


@pytest.mark.skipif(TEMPORAL is None, reason="the temporal CLI is not installed")
def test_hello_workflow_runs_on_a_local_dev_server():
    async def go():
        async with await WorkflowEnvironment.start_local(dev_server_existing_path=TEMPORAL, ip="127.0.0.1", ui=False) as env:
            return await run_hello(env.client, "test")

    assert asyncio.run(go()) == "Hello, test. The worker ran this activity."
