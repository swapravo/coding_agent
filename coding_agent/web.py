"""A one-page website that shows the agents work live.

Durable runs (Temporal; see docs/TEMPORAL_PLAN.md):
    temporal server start-dev --ip 127.0.0.1 --db-filename .temporal/dev.db
    python -m coding_agent.worker --provider openrouter --env-file .env
    python -m coding_agent.web --engine temporal --runs-dir runs        # then open http://127.0.0.1:8765

Simple runs in this process (no Temporal; a crash loses the run):
    python -m coding_agent.web --engine local --env-file .env

The page has a chat box. A request starts the whole flow. The server streams each event of each
agent to the page with server-sent events: which agent runs, and for each turn the plan, the tool
call (act), and the tool result (observe). With Temporal, the events come from the run's event log
(<run>/events/*.jsonl), and the page can Resume a paused run, and Retry or Skip a failed agent.
If the web server restarts, it finds the runs that still run and shows them again.

It listens on 127.0.0.1 only. API keys stay on the server (local) or in the worker (temporal).
One run at a time. The server uses only the standard library (plus the Temporal client).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import pipeline, providers, telemetry

STATIC = Path(__file__).parent / "web_static" / "index.html"
MAX_BODY_BYTES = 20_000
ID_PATTERN = re.compile(r"^[0-9a-f]{12}$")
AGENT_PATTERN = re.compile(r"^[a-z_]{1,40}$")
TAIL_EVERY = 0.2  # seconds between two reads of the event log


class Run:
    def __init__(self, run_id: str, request: str, agents: list[str], model: str):
        self.id = run_id
        self.request = request
        self.agents = agents
        self.model = model
        self.events: list[dict[str, Any]] = []
        self.finished = False
        self.cancel = threading.Event()
        self.cond = threading.Condition()

    def emit(self, event: dict[str, Any]) -> None:
        with self.cond:
            event["i"] = len(self.events)
            self.events.append(event)
            self.cond.notify_all()

    def finish(self, status: str, error: str | None = None) -> None:
        with self.cond:
            if self.finished:
                return
        self.emit({"kind": "run_done", "status": status, "error": error, "t": time.time()})
        with self.cond:
            self.finished = True
            self.cond.notify_all()


class ControlError(Exception):
    """A control (resume, retry, skip) that this engine or this run cannot do."""


class BaseApp:
    engine = "base"

    def __init__(self, provider: str, base_dir: Path, models: list[str]):
        self.provider = provider
        self.models = models
        self.base_dir = base_dir
        self.runs: dict[str, Run] = {}
        self.lock = threading.Lock()

    def active(self) -> Run | None:
        return next((r for r in self.runs.values() if not r.finished), None)

    def _new_run(self, request: str, model: str, include_coder: bool) -> Run:
        with self.lock:
            if self.active():
                raise RuntimeError("a run is already active")
            run = Run(uuid.uuid4().hex[:12], request, pipeline.planned_agents(include_coder), model)
            self.runs[run.id] = run
        return run

    def start(self, request: str, model: str, include_coder: bool) -> Run:
        raise NotImplementedError

    def stop(self, run: Run) -> None:
        raise NotImplementedError

    def resume(self, run: Run) -> None:
        raise ControlError("this engine cannot resume a run.")

    def retry(self, run: Run, agent: str) -> None:
        raise ControlError("this engine cannot retry an agent.")

    def skip(self, run: Run, agent: str) -> None:
        raise ControlError("this engine cannot skip an agent.")


class App(BaseApp):
    """Runs the flow in a thread of this process (pipeline.py). Nothing survives a crash."""

    engine = "local"

    def __init__(self, provider: str, env_file: str | None, base_dir: Path, models: list[str]):
        super().__init__(provider, base_dir, models)
        self.client = providers.make_client(provider, env_file)  # raises ProviderError if the key is missing

    def start(self, request: str, model: str, include_coder: bool) -> Run:
        run = self._new_run(request, model, include_coder)
        threading.Thread(target=self._work, args=(run, include_coder), daemon=True).start()
        return run

    def stop(self, run: Run) -> None:
        run.cancel.set()

    def _work(self, run: Run, include_coder: bool) -> None:
        run.emit({"kind": "run_start", "request": run.request, "agents": run.agents, "model": run.model, "t": time.time()})
        try:
            status = pipeline.run_pipeline(
                run.request, self.base_dir / run.id, client=self.client,
                model=providers.resolve_model(self.provider, run.model), compat=self.provider != "anthropic",
                include_coder=include_coder, emit=run.emit, cancel=run.cancel, provider=self.provider,
            )
            run.finish(status)
        except Exception as error:
            run.finish("failed", f"{type(error).__name__}: {error}"[:300])


# ---- Temporal engine -----------------------------------------------------------------------


class EventTail:
    """Reads the new lines of every <run>/events/*.jsonl file and gives them to the Run."""

    def __init__(self, run: Run, folder: Path):
        self.run = run
        self.folder = folder
        self.offsets: dict[Path, int] = {}
        self.lock = threading.Lock()

    def poll(self) -> None:
        with self.lock:
            fresh: list[dict[str, Any]] = []
            if self.folder.is_dir():
                for path in sorted(self.folder.glob("*.jsonl")):
                    offset = self.offsets.get(path, 0)
                    with path.open("rb") as handle:
                        handle.seek(offset)
                        data = handle.read()
                    end = data.rfind(b"\n") + 1  # only complete lines; a line that is being written waits
                    for line in data[:end].splitlines():
                        try:
                            fresh.append(json.loads(line))
                        except ValueError:
                            continue
                    self.offsets[path] = offset + end
            fresh.sort(key=lambda e: e.get("t", 0))
            for event in fresh:
                if event.get("kind") == "run_done":  # the Run sends its own, with the final status
                    continue
                if event.get("kind") == "start":
                    event.setdefault("model", self.run.model)
                self.run.emit(event)


class TemporalApp(BaseApp):
    """Starts a RunWorkflow for each request. A worker process runs it (python -m coding_agent.worker)."""

    engine = "temporal"

    def __init__(self, provider: str, base_dir: Path, models: list[str], address: str, task_queue: str):
        super().__init__(provider, base_dir, models)
        from temporalio.client import Client

        self.task_queue = task_queue
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="temporal-client", daemon=True).start()
        self.client = self._call(Client.connect(address), timeout=10)

    def _call(self, coroutine: Any, timeout: float = 30) -> Any:
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)

    @staticmethod
    def workflow_id(run_id: str) -> str:
        return f"run-{run_id}"

    def _handle(self, run: Run) -> Any:
        from .durable.workflows import RunWorkflow

        return self.client.get_workflow_handle_for(RunWorkflow.run, self.workflow_id(run.id))  # typed result

    def start(self, request: str, model: str, include_coder: bool) -> Run:
        from .durable.activities import ModelOptions
        from .durable.workflows import RunInput, RunWorkflow

        run = self._new_run(request, model, include_coder)
        run_dir = (self.base_dir / run.id).resolve()
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "run.json").write_text(json.dumps({"id": run.id, "request": request, "agents": run.agents,
                                                      "model": model, "workflow_id": self.workflow_id(run.id)}))
        options = ModelOptions(provider=self.provider, model=providers.resolve_model(self.provider, model),
                               compat=self.provider != "anthropic", max_tokens=16_000)
        inp = RunInput(run_dir=str(run_dir), request=request, options=options, include_coder=include_coder)
        try:
            self._call(self.client.start_workflow(RunWorkflow.run, inp, id=self.workflow_id(run.id),
                                                  task_queue=self.task_queue))
        except Exception:
            with self.lock:
                del self.runs[run.id]
            raise
        self._attach(run, run_dir)
        return run

    def _attach(self, run: Run, run_dir: Path) -> None:
        run.emit({"kind": "run_start", "request": run.request, "agents": run.agents, "model": run.model,
                  "workflow_id": self.workflow_id(run.id), "t": time.time()})
        tail = EventTail(run, run_dir / "events")

        def follow() -> None:
            future = asyncio.run_coroutine_threadsafe(self._handle(run).result(), self.loop)
            while not future.done():
                tail.poll()
                time.sleep(TAIL_EVERY)
            tail.poll()
            try:
                outcome = future.result()
                run.finish(outcome.status)
            except Exception as error:
                cause = getattr(error, "cause", None) or error
                run.finish("failed", f"{type(cause).__name__}: {cause}"[:300])

        threading.Thread(target=follow, name=f"follow-{run.id}", daemon=True).start()

    def recover(self) -> list[str]:
        """Show again the runs that still run (after a restart of the web server)."""
        from temporalio.client import WorkflowExecutionStatus

        found = []
        for meta in sorted(self.base_dir.glob("*/run.json")):
            try:
                info = json.loads(meta.read_text())
                if not ID_PATTERN.match(info.get("id", "")):
                    continue
                description = self._call(self.client.get_workflow_handle(info["workflow_id"]).describe())
            except Exception:
                continue
            if description.status != WorkflowExecutionStatus.RUNNING:
                continue
            run = Run(info["id"], info["request"], info["agents"], info["model"])
            with self.lock:
                self.runs[run.id] = run
            self._attach(run, meta.parent)
            found.append(run.id)
        return found

    def _signal(self, run: Run, name: str, *args: Any) -> None:
        if run.finished:
            raise ControlError("the run has ended.")
        self._call(self._handle(run).signal(name, *args))

    def stop(self, run: Run) -> None:
        self._signal(run, "stop")

    def resume(self, run: Run) -> None:
        self._signal(run, "resume")

    def retry(self, run: Run, agent: str) -> None:
        self._signal(run, "retry_agent", agent)

    def skip(self, run: Run, agent: str) -> None:
        self._signal(run, "skip_agent", agent)


# ---- HTTP ----------------------------------------------------------------------------------


def make_handler(app: BaseApp, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version = "agent-live"

        def log_message(self, *args):  # quiet
            pass

        def _host_ok(self) -> bool:  # blocks DNS-rebinding
            return self.headers.get("Host", "") in allowed_hosts

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data: Any) -> None:
            self._send(code, json.dumps(data).encode())

        def do_GET(self):
            if not self._host_ok():
                return self._json(403, {"error": "bad host"})
            path = self.path.split("?")[0]
            if path == "/":
                return self._send(200, STATIC.read_bytes(), "text/html; charset=utf-8")
            if path == "/api/config":
                active = app.active()
                return self._json(200, {"models": app.models, "provider": app.provider, "engine": app.engine,
                                        "active": {"id": active.id, "agents": active.agents, "request": active.request,
                                                   "model": active.model} if active else None})
            match = re.fullmatch(r"/api/events/([0-9a-f]{12})", path)
            if match and match.group(1) in app.runs:
                return self._stream(app.runs[match.group(1)])
            self._json(404, {"error": "not found"})

        def do_POST(self):
            if not self._host_ok():
                return self._json(403, {"error": "bad host"})
            origin = self.headers.get("Origin")
            if origin and origin.removeprefix("http://") not in allowed_hosts:
                return self._json(403, {"error": "bad origin"})
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self._json(415, {"error": "send JSON"})
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                return self._json(413, {"error": "too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(400, {"error": "bad JSON"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "send a JSON object"})
            if self.path == "/api/run":
                request = str(body.get("request", "")).strip()
                model = str(body.get("model", ""))
                if not request or len(request) > pipeline.MAX_REQUEST_CHARS:
                    return self._json(400, {"error": f"write a request of 1 to {pipeline.MAX_REQUEST_CHARS} characters"})
                if model not in app.models:
                    return self._json(400, {"error": "unknown model"})
                try:
                    run = app.start(request, model, bool(body.get("coder")))
                except RuntimeError as error:
                    if "already active" in str(error):
                        return self._json(409, {"error": "a run is already active"})
                    return self._json(503, {"error": f"cannot start the run: {error}"[:300]})
                return self._json(200, {"id": run.id, "agents": run.agents})
            match = re.fullmatch(r"/api/(stop|resume|retry|skip)/([0-9a-f]{12})", self.path)
            if match and match.group(2) in app.runs:
                action, run = match.group(1), app.runs[match.group(2)]
                agent = str(body.get("agent", ""))
                if action in ("retry", "skip") and (not AGENT_PATTERN.match(agent) or agent not in run.agents):
                    return self._json(400, {"error": "unknown agent"})
                try:
                    if action == "stop":
                        app.stop(run)
                    elif action == "resume":
                        app.resume(run)
                    else:
                        getattr(app, action)(run, agent)
                except ControlError as error:
                    return self._json(409, {"error": str(error)})
                except Exception as error:  # the Temporal server is not reachable
                    return self._json(503, {"error": f"{type(error).__name__}: {error}"[:300]})
                return self._json(200, {"ok": True})
            self._json(404, {"error": "not found"})

        def _stream(self, run: Run) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            try:
                sent = int(self.headers.get("Last-Event-ID", "-1")) + 1
            except ValueError:
                sent = 0
            try:
                while True:
                    with run.cond:
                        while sent >= len(run.events) and not run.finished:
                            if not run.cond.wait(timeout=15):
                                break
                        batch = run.events[sent:]
                        done = run.finished and sent + len(batch) >= len(run.events)
                    if not batch:
                        if done:
                            return
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                        continue
                    for event in batch:
                        self.wfile.write(f"id: {event['i']}\ndata: {json.dumps(event)}\n\n".encode())
                    self.wfile.flush()
                    sent += len(batch)
                    if done:
                        return
            except (BrokenPipeError, ConnectionResetError):
                return

    return Handler


def main(argv: list[str] | None = None) -> int:
    from .durable import DEFAULT_ADDRESS

    parser = argparse.ArgumentParser(prog="coding_agent.web", description="Live one-page view of the agents.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--engine", default="temporal", choices=["temporal", "local"],
                        help="temporal: durable runs on a Temporal server (needs a worker). local: runs in this process.")
    parser.add_argument("--address", default=DEFAULT_ADDRESS, help="Temporal server (engine temporal).")
    parser.add_argument("--task-queue", default=None, help="Temporal task queue (engine temporal).")
    parser.add_argument("--provider", default="openrouter", choices=["anthropic", "openrouter"])
    parser.add_argument("--env-file", default=None, help="Engine local: read the provider key from this file.")
    parser.add_argument("--models", nargs="*", default=None, help="Models in the drop-down. Default depends on the provider.")
    parser.add_argument("--runs-dir", default=None, help="Where each run writes its PRDs, code and events. "
                        "Default: a new temporary directory. Use a fixed folder with engine temporal, so a restart finds the runs.")
    args = parser.parse_args(argv)
    models = args.models or (list(providers.OPENROUTER_MODELS) if args.provider == "openrouter" else [loop_default()])
    base = Path(args.runs_dir or tempfile.mkdtemp(prefix="coding_agent_web_"))
    base.mkdir(parents=True, exist_ok=True)
    try:
        if args.engine == "local":
            app: BaseApp = App(args.provider, args.env_file, base, models)
            telemetry.setup("coding-agent-web")  # the local engine runs the agents in this process
        else:
            from .durable.workflows import TASK_QUEUE

            app = TemporalApp(args.provider, base, models, args.address, args.task_queue or TASK_QUEUE)
            recovered = app.recover()
            if recovered:
                print(f"Found {len(recovered)} run(s) that still run: {', '.join(recovered)}")
    except providers.ProviderError as error:
        print(f"error: {error}")
        return 2
    except Exception as error:  # no Temporal server
        print(f"error: cannot reach the Temporal server at {args.address}: {error}\n"
              "Start it: temporal server start-dev --ip 127.0.0.1 --db-filename .temporal/dev.db")
        return 2
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(app, args.port))
    server.daemon_threads = True
    print(f"Open http://127.0.0.1:{args.port}   (engine {app.engine}, provider {args.provider}; runs are saved in {base})",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


def loop_default() -> str:
    from .loop import DEFAULT_MODEL

    return DEFAULT_MODEL


if __name__ == "__main__":
    raise SystemExit(main())
