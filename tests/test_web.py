"""Phase 6: the web server on Temporal (fake models, no cost) and the event-log tail."""

import asyncio
import json
import shutil
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from coding_agent import web

pytest.importorskip("temporalio")

from temporalio.testing import WorkflowEnvironment  # noqa: E402

from coding_agent.durable import activities as acts  # noqa: E402
from coding_agent.durable.workflows import AgentWorkflow, RunWorkflow  # noqa: E402

from test_run_workflow import Router  # noqa: E402
from test_store import status_error  # noqa: E402

TEMPORAL = shutil.which("temporal")
QUEUE = "web-test"


def test_event_tail_reads_only_complete_lines_in_time_order(tmp_path):
    run = web.Run("0" * 12, "req", ["backend"], "glm-5.3")
    tail = web.EventTail(run, tmp_path)
    tail.poll()  # no folder yet
    (tmp_path / "backend.jsonl").write_text(json.dumps({"kind": "start", "agent": "backend", "t": 2}) + "\n"
                                            + '{"kind": "act", "agent": "back')  # the second line is still being written
    (tmp_path / "run.jsonl").write_text(json.dumps({"kind": "needs_attention", "agent": "run", "t": 1}) + "\n"
                                        + json.dumps({"kind": "run_done", "agent": "run", "t": 3}) + "\n")
    tail.poll()
    assert [(e["kind"], e["i"]) for e in run.events] == [("needs_attention", 0), ("start", 1)]
    assert run.events[1]["model"] == "glm-5.3"  # the page shows the model
    with (tmp_path / "backend.jsonl").open("a") as handle:
        handle.write('end", "t": 4}\n')
    tail.poll()
    assert run.events[-1]["kind"] == "act" and len(run.events) == 3


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(port, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def serve(app):
    port = free_port()
    server = ThreadingHTTPServer(("127.0.0.1", port), web.make_handler(app, port))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, port


def wait_for(predicate, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.mark.skipif(TEMPORAL is None, reason="the temporal CLI is not installed")
def test_web_runs_the_flow_on_temporal_and_survives_a_restart(tmp_path):
    router = Router(first={"backend": status_error(400, "messages: bad field")})

    def scenario(address):
        app = web.TemporalApp("openrouter", tmp_path, ["deepseek-v4-pro"], address, QUEUE)
        server, port = serve(app)
        status, body = call(port, "POST", "/api/run", {"request": "A todo app.", "model": "deepseek-v4-pro"})
        assert status == 200, body
        run_id = json.loads(body)["id"]
        assert call(port, "POST", "/api/run", {"request": "Another.", "model": "deepseek-v4-pro"})[0] == 409
        run = app.runs[run_id]
        wait_for(lambda: any(e["kind"] == "needs_attention" for e in run.events))
        server.shutdown()

        # The web server restarts. The new one finds the run and its events, and the controls work.
        again = web.TemporalApp("openrouter", tmp_path, ["deepseek-v4-pro"], address, QUEUE)
        assert again.recover() == [run_id]
        server, port = serve(again)
        config = json.loads(call(port, "GET", "/api/config")[1])
        assert config["engine"] == "temporal" and config["active"]["id"] == run_id
        assert call(port, "POST", f"/api/skip/{run_id}", {"agent": "nobody"})[0] == 400
        assert call(port, "POST", f"/api/retry/{run_id}", {"agent": "backend"}) == (200, '{"ok": true}')
        status, stream = call(port, "GET", f"/api/events/{run_id}")  # the stream ends when the run ends
        events = [json.loads(line[6:]) for line in stream.splitlines() if line.startswith("data: ")]
        assert call(port, "POST", f"/api/resume/{run_id}", {})[0] == 409  # the run has ended
        server.shutdown()
        return events

    async def go():
        async with await WorkflowEnvironment.start_local(dev_server_existing_path=TEMPORAL, ip="127.0.0.1", ui=False) as env:
            async with acts.make_worker(env.client, QUEUE, acts.AgentActivities(lambda provider: router),
                                        workflows=[RunWorkflow, AgentWorkflow]):
                return await asyncio.to_thread(scenario, env.client.service_client.config.target_host)

    events = asyncio.run(go())
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "run_start" and kinds[-1] == "run_done" and events[-1]["status"] == "done", events[-1]
    assert "needs_attention" in kinds and "reopened" in kinds
    outputs = {e["agent"] for e in events if e["kind"] == "output"}
    assert outputs == {"product_architect", "backend", "frontend", "data_modelling", "orchestrator"}
    assert [e["i"] for e in events] == list(range(len(events)))
