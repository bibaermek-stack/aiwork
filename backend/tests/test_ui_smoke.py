"""Browser smoke test of the built dashboard (Playwright via Node) against a live API with synthetic data.

Skipped automatically when Node, Playwright, a browser or `frontend/dist` is not available — it never needs network access.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from recruiter.api import create_api
from recruiter.enums import Mode, SystemState
from recruiter.worker.runner import Worker

from .helpers import OP, SLOTS, inbound, make_app

REPO = Path(__file__).resolve().parents[2]
DIST = REPO / "frontend" / "dist"
SCRIPT = REPO / "frontend" / "e2e" / "smoke.cjs"
TOKEN = "ui-smoke-token-0123456789abcdef"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _node_can_use_playwright() -> bool:
    node = shutil.which("node")
    if not node:
        return False
    r = subprocess.run([node, "-e", "require('playwright')"], capture_output=True, cwd=str(REPO / "frontend"), check=False)
    return r.returncode == 0


pytestmark = pytest.mark.skipif(
    not (DIST / "index.html").exists() or not SCRIPT.exists() or not _node_can_use_playwright(),
    reason="needs `npm run build` in frontend/, Node and Playwright",
)


class Clock:
    t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def live_server(tmp_path):
    app = make_app(tmp_path, api_token=TOKEN)
    with app.db.session() as s:
        app.runtime.set_mode(s, Mode.MANUAL, OP)  # every draft waits for a human
        app.runtime.set_interview_slots_config(s, SLOTS, OP)
        app.runtime.set_state(s, SystemState.RUNNING, OP)
    inbound(app, 'Привет <img src=x onerror="window.__xss=1"><script>window.__xss=1</script>', kid="K-XSS", name="Хакер Хакеров")
    inbound(app, "Меня зовут Данияр Серіков, Астана, на самокате", kid="K-2")
    inbound(app, "Здравствуйте, интересует работа", kid="K-3", name="Айдос Нуров")
    worker, clock = Worker(app, clock=(c := Clock()), worker_id="ui-smoke"), c
    for _ in range(3):
        worker.tick()
        clock.t += 400

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_api(app, static_dir=DIST), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started, "API did not start"
    yield app, f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)
    app.db.dispose()


def test_dashboard_in_a_real_browser(live_server):
    app, base = live_server
    env = {**os.environ, "BASE_URL": base, "API_TOKEN": TOKEN}
    env.setdefault("NODE_PATH", subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, check=False).stdout.strip())
    r = subprocess.run([shutil.which("node") or "node", str(SCRIPT)], capture_output=True, text=True, env=env, timeout=240,
                       cwd=str(REPO / "frontend"), check=False)
    if r.returncode == 77:
        pytest.skip("no browser available: " + r.stdout.strip()[:200])
    assert r.returncode == 0, f"UI smoke failed:\n{r.stdout}\n{r.stderr[-2000:]}"
    assert '"problems": []' in r.stdout.replace("\n", "").replace("  ", " ") or '"problems":[]' in r.stdout.replace(" ", "").replace("\n", "")
