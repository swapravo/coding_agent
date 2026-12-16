"""The event log of a run: one JSON-lines file per agent, under <run>/events/.

Activities write here directly (an activity cannot stream to a workflow). The page will read
from this log in phase 6, so the events survive a restart of the web server.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from coding_agent.store import _name

_lock = threading.Lock()


class EventLog:
    def __init__(self, run_dir: str | Path) -> None:
        self.folder = Path(run_dir) / "events"

    def _path(self, agent: str) -> Path:
        return self.folder / f"{_name(agent, 'agent')}.jsonl"

    def append(self, agent: str, kind: str, data: dict[str, Any]) -> None:
        line = json.dumps({**data, "agent": agent, "kind": kind, "t": time.time()}, default=str, ensure_ascii=False)
        path = self._path(agent)
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def read(self, agent: str) -> list[dict[str, Any]]:
        path = self._path(agent)
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
