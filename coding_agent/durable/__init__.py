"""Durable runs with Temporal (see docs/TEMPORAL_PLAN.md).

Phase 0: `hello` checks that a Temporal server and a worker can run one workflow.
The agent workflows come in later phases. They call the steps in `coding_agent.loop`.
"""

DEFAULT_ADDRESS = "127.0.0.1:7233"  # the local development server: temporal server start-dev
