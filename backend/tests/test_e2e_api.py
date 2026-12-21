"""End-to-end through the HTTP API only — exactly what the dashboard operator does — with the real worker loop.

Synthetic courier, semi-automatic mode, mock Kaspi and mock WhatsApp. The test is the executable form of the brief's hard rules:
a candidate's claim is not a registration; only a human confirms; the report goes out once, in the exact format, to the
allow-listed supervisor, and only after a human approved it.
"""

from __future__ import annotations

from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from recruiter.api import create_api
from recruiter.models import AuditLog
from recruiter.worker.runner import Worker

from .helpers import SLOTS, SUPERVISOR, make_app

TOKEN = "t0ken-for-tests-1234567890"
OPERATOR = "Нұрлан Сәрсенов"


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def env(tmp_path):
    app = make_app(tmp_path, api_token=TOKEN)
    clock = Clock()
    worker = Worker(app, clock=clock, worker_id="e2e-worker")
    client = TestClient(create_api(app, static_dir=tmp_path / "nodist"))
    client.headers.update({"Authorization": f"Bearer {TOKEN}", "X-Operator": quote(OPERATOR)})
    yield app, worker, clock, client
    app.db.dispose()


class Journey:
    """Small helper that speaks the way the dashboard does."""

    def __init__(self, app, worker, clock, client) -> None:
        self.app, self.worker, self.clock, self.api = app, worker, clock, client
        self.n = 0

    def ok(self, r):
        assert r.status_code == 200, (r.request.method, r.request.url.path, r.status_code, r.text)
        return r.json()

    def tick(self, times: int = 2) -> None:
        for _ in range(times):
            self.worker.tick()
            self.clock.t += 400

    def candidate_says(self, text: str) -> None:
        self.n += 1
        self.ok(self.api.post("/api/inbox", json={"text": text, "kaspi_candidate_id": "K-E2E", "name": None}))
        self.tick()

    def outbox(self, *states: str) -> list[dict]:
        return self.ok(self.api.get("/api/outbox", params={"state": list(states)}))

    def approve_all_pending(self) -> list[dict]:
        done = []
        for row in reversed(self.outbox("PENDING_APPROVAL")):
            done.append(self.ok(self.api.post(f"/api/outbox/{row['id']}/approve", json={})))
        self.tick()
        return done

    def operator_pastes_into_kaspi(self) -> int:
        """Kaspi has no send API: the operator copies each text into the Kaspi chat and presses 'sent'."""
        rows = self.outbox("MANUAL_REQUIRED")
        for row in rows:
            self.ok(self.api.post(f"/api/outbox/{row['id']}/confirm-sent"))
        return len(rows)

    def candidate(self) -> dict:
        """The candidate view (`status`, `candidate_id`, …) of the only candidate in the system."""
        items = self.ok(self.api.get("/api/candidates", params={"q": ""}))["items"]
        assert len(items) == 1
        return self.ok(self.api.get(f"/api/candidates/{items[0]['candidate_id']}"))["candidate"]


def test_full_journey_over_http_with_every_human_gate(env):
    app, worker, clock, client = env
    j = Journey(app, worker, clock, client)

    # --- operator configures the system (all human decisions, all through the API) ------------------------------------------
    j.ok(client.put("/api/settings/mode", json={"mode": "SEMI_AUTO"}))
    j.ok(client.put("/api/settings/interview-slots", json=SLOTS))
    j.ok(client.put("/api/settings/registration-link", json={"url": "https://example.test/register", "confirmed_by": "supervisor Aibek"}))
    kb = j.ok(client.post("/api/kb", json={"category": "working_conditions", "title": "Какой график работы курьера",
                                           "answer": "График гибкий, выбираете смены сами.", "language": "ru",
                                           "keywords": "график смена гибкий"}))
    assert kb["status"] == "DRAFT"
    j.ok(client.post(f"/api/kb/{kb['id']}/verify", json={"ttl_days": 30}))
    j.ok(client.post("/api/system/start"))

    # --- a new applicant asks a question: answered ONLY from the verified knowledge base ------------------------------------
    j.candidate_says("Здравствуйте, какой график работы?")
    pending = j.outbox("PENDING_APPROVAL", "MANUAL_REQUIRED", "APPROVED")
    assert any("График гибкий" in r["body"] for r in pending), [r["body"] for r in pending]
    j.approve_all_pending()
    j.operator_pastes_into_kaspi()
    assert not app.whatsapp.sent, "nothing may reach WhatsApp during the candidate conversation"

    # --- candidate provides the details -> interview proposal that a human approves -------------------------------------
    j.candidate_says("Меня зовут Данияр Серіков, Астана, на самокате")
    proposals = [r for r in j.outbox("PENDING_APPROVAL", "MANUAL_REQUIRED") if r["kind"] == "INTERVIEW_PROPOSAL"]
    assert proposals, "an interview proposal should be waiting"
    j.approve_all_pending()
    j.operator_pastes_into_kaspi()
    j.candidate_says("1")
    # the slot is only booked after the human-approved confirmation really reached the candidate
    assert j.candidate()["status"] == "CONTACTED"
    confirmation = [r for r in j.outbox("PENDING_APPROVAL") if r["kind"] == "INTERVIEW_CONFIRMATION"]
    assert len(confirmation) == 1
    j.approve_all_pending()
    j.operator_pastes_into_kaspi()
    j.tick()
    assert j.candidate()["status"] == "INTERVIEW_SCHEDULED"
    cid = j.candidate()["candidate_id"]

    # --- the interview is attended; ONLY a human records attendance -------------------------------------------------------
    assert j.ok(client.post(f"/api/candidates/{cid}/attendance", json={"status": "COMPLETED"}))
    j.tick(3)
    j.approve_all_pending()
    j.operator_pastes_into_kaspi()
    assert j.candidate()["status"] == "REGISTRATION_PENDING"
    assert any("https://example.test/register" in m["body"] for m in j.outbox("SENT", "DELIVERED",  "MANUAL_REQUIRED"))

    # --- "I registered" is a claim, never a fact ---------------------------------------------------------------------------
    j.candidate_says("Я зарегистрировался")
    assert j.candidate()["status"] != "REGISTERED"
    assert not [r for r in j.outbox("PENDING_APPROVAL", "APPROVED", "SENT", "DELIVERED") if r["kind"] == "SUPERVISOR_REPORT"]
    assert j.ok(client.post(f"/api/candidates/{cid}/prepare-report"))["state"] == "BLOCKED"  # preview only
    assert not app.whatsapp.sent

    # --- the human confirms -> a report DRAFT appears, still nothing is sent ----------------------------------------------
    j.ok(client.post(f"/api/candidates/{cid}/confirm-registration"))
    j.tick(2)
    reports = [r for r in j.outbox("PENDING_APPROVAL") if r["kind"] == "SUPERVISOR_REPORT"]
    assert len(reports) == 1 and reports[0]["body"] == "Зарегистрирован курьер ✅\n\nФИО: Данияр Серіков\n\nГород: Астана"
    assert reports[0]["recipient"] == SUPERVISOR  # the approver sees exactly who it will go to (MCP, by contrast, masks it)
    assert not app.whatsapp.sent

    # --- the human approves it; it is sent exactly once to the allow-listed supervisor -------------------------------------
    j.ok(client.post(f"/api/outbox/{reports[0]['id']}/approve", json={}))
    j.tick(3)
    assert len(app.whatsapp.sent) == 1
    sent = app.whatsapp.sent[0]
    assert sent["to"] == SUPERVISOR and sent["body"] == "Зарегистрирован курьер ✅\n\nФИО: Данияр Серіков\n\nГород: Астана"
    assert client.post(f"/api/outbox/{reports[0]['id']}/approve", json={}).status_code in (409, 422)  # cannot be approved twice
    again = j.ok(client.post(f"/api/candidates/{cid}/prepare-report"))
    assert again["outbox_id"] == reports[0]["id"]  # same report, never a second one for the same courier
    j.tick(4)
    assert len(app.whatsapp.sent) == 1, "restarts/ticks must never produce a duplicate report"

    # --- final state + audit trail ------------------------------------------------------------------------------------------
    assert j.candidate()["status"] == "SUPERVISOR_NOTIFIED"
    ov = j.ok(client.get("/api/overview"))
    assert ov["stats"]["registered"] == 1 and ov["stats"]["supervisor_notified"] == 1
    with app.db.session() as s:
        audit = list(s.scalars(select(AuditLog)))
    by_action = {}
    for a in audit:
        by_action.setdefault(a.action, []).append(a.actor)
    assert by_action["registration.confirmed"] == [f"human:{OPERATOR}"]
    assert all(actor == f"human:{OPERATOR}" for actor in by_action.get("outbox.approve", [f"human:{OPERATOR}"]))
    assert any(a == f"human:{OPERATOR}" for a in by_action.get("interview.attendance", []))
