"""Export this repo's graphify graph as an Obsidian vault in graphify-out/obsidian.

    .venv/bin/python scripts/export_obsidian.py [--rebuild]

The vendored design library (vendor/) is left out: it is about 5,000 of the 6,400 nodes and hides the
repo's own code. Communities keep the names graphify gave them from their hub node (no LLM is called).
The graph view colours notes by folder. In Obsidian, use File > Open Vault > Open folder as vault once;
after that, run this script again to refresh the notes.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "graphify-out"
VAULT = OUT / "obsidian"
LEFT_OUT = ("vendor/",)

# First match wins, so the narrower folder comes before the wider one.
COLOURS = [
    ("[source_file:tests]", 0x4CAF50),
    ("[source_file:coding_agent/durable]", 0x9C6ADE),
    ("[source_file:coding_agent]", 0x4A90E2),
    ("[source_file:prompts]", 0xF5A623),
    ("[source_file:examples]", 0x26A69A),
    ("[source_file:PROMPT_LOG] OR [source_file:DECISIONS] OR [source_file:docs] OR [source_file:architecture]", 0xE0C341),
]


def filtered_graph(graph: dict) -> dict:
    keep = {n["id"] for n in graph["nodes"] if not (n.get("source_file") or "").startswith(LEFT_OUT)}
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] in keep]
    graph["links"] = [e for e in graph["links"] if e["source"] in keep and e["target"] in keep]
    graph["hyperedges"] = [h for h in graph.get("hyperedges", [])
                           if isinstance(h, dict) and set(h.get("nodes", [])) <= keep]
    return graph


def keep_settings() -> dict | None:
    """Obsidian's own settings for the vault (open tabs, graph view), kept across a refresh."""
    graph_view = VAULT / ".obsidian" / "graph.json"
    return json.loads(graph_view.read_text()) if graph_view.is_file() else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rebuild", action="store_true", help="update graph.json from the code first")
    args = parser.parse_args()

    if args.rebuild:
        from coding_agent.tools.graph import build_graph
        print(build_graph(ROOT))

    graph = filtered_graph(json.loads((OUT / "graph.json").read_text(encoding="utf-8")))
    settings = keep_settings()
    with tempfile.TemporaryDirectory(prefix="obsidian_export_") as work:
        work_dir = Path(work)
        (work_dir / "graph.json").write_text(json.dumps(graph), encoding="utf-8")
        command = [sys.executable, "-I", "-m", "graphify", "export", "obsidian",
                   "--graph", str(work_dir / "graph.json"), "--dir", str(VAULT)]
        labels = OUT / ".graphify_labels.pending.json"
        if labels.is_file():
            command += ["--labels", str(labels)]
        if VAULT.exists():
            # Only notes and the canvas are replaced; .obsidian (Obsidian's settings) stays.
            for item in VAULT.iterdir():
                if item.name != ".obsidian":
                    shutil.rmtree(item) if item.is_dir() else item.unlink()
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ}  # no API keys
        done = subprocess.run(command, cwd=work_dir, env=env, capture_output=True, text=True)
        if done.returncode != 0:
            print(done.stderr or done.stdout, file=sys.stderr)
            return done.returncode

    graph_view = VAULT / ".obsidian" / "graph.json"
    view = settings or (json.loads(graph_view.read_text()) if graph_view.is_file() else {})
    view["colorGroups"] = [{"query": q, "color": {"a": 1, "rgb": c}} for q, c in COLOURS]
    graph_view.parent.mkdir(parents=True, exist_ok=True)
    graph_view.write_text(json.dumps(view, indent=2))
    notes = sum(1 for p in VAULT.glob("*.md"))
    print(f"{notes} notes ({len(graph['nodes'])} nodes, {len(graph['links'])} edges) in {VAULT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
