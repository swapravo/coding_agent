"""The run store: the directory version of section 5 of docs/TEMPORAL_PLAN.md.

Large data does not go into the Temporal history. It goes here, and the workflow keeps
only the key (the "claim check" pattern). Nothing is overwritten: each saved state gets a
new key, so a retry of a step can never damage a good state.

Layout, under one run folder:
  states/<agent>/<seq>-<sha256 prefix>.json     every saved AgentState of the agent
  tools/<agent>/<call id>.json                  results of tool calls that are not safe to run twice
  artifacts/<name>/v<n>/<files>                 PRDs and reports, one version per save
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .loop import AgentState
from .tools import ToolResult
from .tools.write import atomic_write_bytes

_NAME = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_STATE_KEY = re.compile(r"^states/([A-Za-z0-9_-]{1,100})/(\d{6})-([0-9a-f]{16})\.json$")


class StoreError(Exception):
    pass


def _name(value: str, what: str) -> str:
    if not isinstance(value, str) or not _NAME.match(value):
        raise StoreError(f"{what} '{value}' is not a safe name (letters, digits, '_' and '-' only).")
    return value


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


class ToolLedger:
    """Results of tool calls, by call id. A call that is run again gets the stored result."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _path(self, call_id: str) -> Path:
        safe = call_id if _NAME.match(call_id or "") else "h-" + hashlib.sha256(str(call_id).encode()).hexdigest()[:32]
        return self.folder / f"{safe}.json"

    def get(self, call_id: str) -> ToolResult | None:
        path = self._path(call_id)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("call_id") != call_id:
            raise StoreError(f"the stored result for tool call '{call_id}' is for another call.")
        return ToolResult(content=data["content"], is_error=data["is_error"])

    def put(self, call_id: str, result: ToolResult) -> None:
        data = {"call_id": call_id, "content": result.content, "is_error": result.is_error}
        atomic_write_bytes(self._path(call_id), json.dumps(data, ensure_ascii=False).encode("utf-8"))


class RunStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    # ---- agent states ----

    def put_state(self, agent: str, state: AgentState) -> str:
        """Save a new version of the state. Return its key. An older version is never changed."""
        folder = self.root / "states" / _name(agent, "agent")
        data = json.dumps(state.to_dict(), ensure_ascii=False, sort_keys=True).encode("utf-8")
        latest = self.latest_state_key(agent)
        seq = int(_STATE_KEY.match(latest).group(2)) + 1 if latest else 1
        key = f"states/{agent}/{seq:06d}-{_digest(data)}.json"
        atomic_write_bytes(folder / Path(key).name, data)
        return key

    def get_state(self, key: str) -> AgentState:
        match = _STATE_KEY.match(key or "")
        if not match:
            raise StoreError(f"'{key}' is not a state key.")
        data = (self.root / key).read_bytes()
        if _digest(data) != match.group(3):
            raise StoreError(f"the state '{key}' is damaged (its hash does not match).")
        return AgentState.from_dict(json.loads(data))

    def state_keys(self, agent: str) -> list[str]:
        folder = self.root / "states" / _name(agent, "agent")
        if not folder.is_dir():
            return []
        keys = [f"states/{agent}/{p.name}" for p in folder.iterdir() if _STATE_KEY.match(f"states/{agent}/{p.name}")]
        return sorted(keys)

    def latest_state_key(self, agent: str) -> str | None:
        keys = self.state_keys(agent)
        return keys[-1] if keys else None

    # ---- tool results ----

    def ledger(self, agent: str) -> ToolLedger:
        return ToolLedger(self.root / "tools" / _name(agent, "agent"))

    # ---- artifacts ----

    def put_artifact(self, name: str, files: dict[str, str]) -> str:
        """Save files (relative path -> text) as a new version of an artifact. Return its key."""
        folder = self.root / "artifacts" / _name(name, "artifact")
        versions = [int(p.name[1:]) for p in folder.glob("v*") if p.name[1:].isdigit()] if folder.is_dir() else []
        key = f"artifacts/{name}/v{max(versions, default=0) + 1}"
        target = (self.root / key).resolve()
        for relative, text in files.items():
            path = (target / relative).resolve()
            if not path.is_relative_to(target):
                raise StoreError(f"artifact file '{relative}' is outside the artifact.")
            atomic_write_bytes(path, text.encode("utf-8"))
        return key

    def get_artifact(self, key: str) -> dict[str, str]:
        if not re.match(r"^artifacts/[A-Za-z0-9_-]{1,100}/v\d+$", key or ""):
            raise StoreError(f"'{key}' is not an artifact key.")
        folder = self.root / key
        return {p.relative_to(folder).as_posix(): p.read_text(encoding="utf-8")
                for p in sorted(folder.rglob("*")) if p.is_file()}
