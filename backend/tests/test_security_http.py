"""HTTP-level security: body-size cap, injection-shaped input, header/path tricks, hostile candidate text."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from recruiter.api import create_api
from recruiter.models import AuditLog, Candidate, Message

from .helpers import make_app

TOKEN = "t0ken-for-tests-1234567890"
H = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def ctx(tmp_path):
    a = make_app(tmp_path, api_token=TOKEN, wa_app_secret="appsecret", max_request_bytes=50_000)
    yield a
    a.db.dispose()


@pytest.fixture
def dist(tmp_path):
    d = tmp_path / "dist"
    (d / "assets").mkdir(parents=True)
    (d / "index.html").write_text("<html>SPA</html>", encoding="utf-8")
    (d / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("TOP-SECRET-OUTSIDE-DIST", encoding="utf-8")
    return d


@pytest.fixture
def client(ctx, dist):
    return TestClient(create_api(ctx, static_dir=dist))


# ------------------------------------------------------------------------------------------ body size cap
def test_oversized_content_length_is_rejected_before_anything_is_read(client):
    big = "x" * 120_000
    r = client.post("/api/inbox", headers=H, json={"text": big[:3000], "name": big})
    assert r.status_code == 413 and r.json() == {"detail": "Request body is too large"}


def test_oversized_unauthenticated_webhook_body_is_rejected(client):
    r = client.post("/webhooks/whatsapp", content=b"{" + b" " * 200_000 + b"}", headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_chunked_body_without_content_length_is_counted_while_streaming(client):
    def chunks():
        for _ in range(100):
            yield b" " * 1000  # 100 kB > the 50 kB test limit, sent chunked (no Content-Length)

    r = client.post("/api/inbox", headers={**H, "Content-Type": "application/json"}, content=chunks())
    assert r.status_code == 413


def test_normal_requests_and_the_larger_upload_path_still_work(client):
    assert client.post("/api/inbox", headers=H, json={"text": "Здравствуйте", "name": "Айдос Нуров"}).status_code == 200
    # the WhatsApp-export upload has its own (bigger) cap: 60 kB passes the generic limit check there
    files = {"file": ("chat.txt", b"12/05/2025, 10:00 - A: hi\n" * 2400, "text/plain")}
    r = client.post("/api/kb/import-file", headers=H, files=files, params={"dry_run": "true"})
    assert r.status_code != 413


# ------------------------------------------------------------------------------------------ injection-shaped input
@pytest.mark.parametrize("payload", ["' OR 1=1 --", "'; DROP TABLE candidates; --", "%' UNION SELECT * FROM audit_log --", "\x00", "💥" * 50])
def test_search_and_filters_are_parameterised(client, ctx, payload):
    client.post("/api/inbox", headers=H, json={"text": "hi", "name": "Айдос Нуров", "phone": "+77011112233"})
    r = client.get("/api/candidates", headers=H, params={"q": payload})
    assert r.status_code == 200 and r.json()["items"] == []
    r = client.get("/api/candidates", headers=H, params={"status": payload})
    assert r.status_code in (200, 422) and r.status_code != 500
    with ctx.db.session() as s:
        assert s.scalar(select(func.count()).select_from(Candidate)) == 1  # table still there, nothing dropped
        assert s.execute(text("SELECT count(*) FROM sqlite_master WHERE name='candidates'")).scalar() == 1


def test_unknown_ids_and_garbage_json_give_clean_errors_not_500(client):
    for path in ("/api/candidates/not-a-real-id", "/api/outbox/99999", "/api/candidates/' OR 1=1"):
        assert client.get(path, headers=H).status_code in (404, 405, 422)
    assert client.post("/api/inbox", headers={**H, "Content-Type": "application/json"}, content=b"{not json").status_code == 422
    assert client.post("/api/inbox", headers=H, json={"text": 123, "name": ["x"]}).status_code == 422
    assert client.post("/api/inbox", headers=H, json={"text": "x" * 4001, "name": "A"}).status_code == 422
    assert client.post("/api/inbox", headers=H, json={"text": "hello"}).status_code in (400, 422)  # nobody to attach it to


# ------------------------------------------------------------------------------------------ header / path tricks
def test_operator_header_cannot_forge_actors_or_inject_log_lines(client, ctx):
    from urllib.parse import quote

    evil = "bob\r\nX-Injected: 1\n[ADMIN] system:root"
    r = client.post("/api/inbox", headers={**H, "X-Operator": quote(evil)}, json={"text": "hi", "name": "Тест Тестов"})
    assert r.status_code == 200
    with ctx.db.session() as s:
        actors = set(s.scalars(select(AuditLog.actor)))
    assert actors
    for a in actors:
        assert "\n" not in a and "\r" not in a and ":" not in a.split(":", 1)[1] and len(a) <= 60, repr(a)
        assert a.startswith(("human:", "agent:", "system:"))
    assert "system:root" not in actors  # a human-supplied name can never become a system/agent actor


def test_static_files_cannot_escape_the_dist_folder(client):
    assert client.get("/assets/app.js").text == "console.log(1)"
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "/assets/../../secret.txt", "/%2e%2e%2f%2e%2e%2fsecret.txt",
                 "/....//secret.txt", "/assets/%2e%2e/%2e%2e/secret.txt"):
        r = client.get(path)
        assert "TOP-SECRET" not in r.text, path
    assert client.get("/api/definitely-missing").status_code in (404, 401)
    assert client.get("/api/definitely-missing", headers=H).status_code == 404  # never the SPA shell for api/ paths
    assert client.get("/webhooks/nothing").status_code == 404


def test_docs_and_openapi_do_not_expose_secrets(client, ctx):
    spec = client.get("/api/openapi.json").text
    assert TOKEN not in spec and "appsecret" not in spec


def test_wrong_token_of_any_shape_is_refused(client):
    for bad in ("", " ", TOKEN[:-1], TOKEN + "x", TOKEN.upper(), "Bearer " + TOKEN, TOKEN + "\u0000"):
        r = client.get("/api/overview", headers={"Authorization": f"Bearer {bad}".encode("latin-1", "ignore")})
        assert r.status_code == 401, repr(bad)
    assert client.get("/api/overview", headers={"Authorization": TOKEN}).status_code == 401  # scheme required
    assert client.get("/api/overview", params={"token": TOKEN}).status_code == 401  # never accepted in the URL (it would be logged)


# ------------------------------------------------------------------------------------------ hostile candidate text
XSS = '<img src=x onerror="window.__xss=1"><script>alert(1)</script>'


def test_script_payload_from_a_candidate_is_stored_as_inert_text_and_served_as_json(client, ctx):
    r = client.post("/api/inbox", headers=H, json={"text": XSS, "name": "Хакер Хакеров"})
    assert r.status_code == 200
    cid = client.get("/api/candidates", headers=H, params={"q": "Хакер"}).json()["items"][0]["candidate_id"]
    detail = client.get(f"/api/candidates/{cid}", headers=H)
    assert detail.headers["content-type"].startswith("application/json")
    assert detail.headers["x-content-type-options"] == "nosniff"
    body = detail.json()
    assert any(XSS in (m.get("text") or "") for m in body["messages"])  # stored verbatim (the UI renders it as plain text)
    assert body["messages"][0].get("untrusted", True) is not False


def test_webhook_signature_is_checked_before_any_parsing(client):
    raw = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "x", "status": "delivered"}]}}]}]}).encode()
    assert client.post("/webhooks/whatsapp", content=raw).status_code in (401, 403)
    bad = "sha256=" + hmac.new(b"wrong", raw, hashlib.sha256).hexdigest()
    assert client.post("/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": bad}).status_code in (401, 403)
    good = "sha256=" + hmac.new(b"appsecret", raw, hashlib.sha256).hexdigest()
    assert client.post("/webhooks/whatsapp", content=raw, headers={"X-Hub-Signature-256": good}).status_code == 200


def test_secret_in_candidate_text_never_reaches_the_database(client, ctx):
    client.post("/api/inbox", headers=H, json={"text": "мой пароль: Qwerty12345 и код из смс 482913", "name": "Секрет Секретов"})
    with ctx.db.session() as s:
        stored = " ".join(s.scalars(select(Message.text)))
        audit = " ".join(str(x) for x in s.scalars(select(AuditLog.details)))
    for leaked in ("Qwerty12345", "482913"):
        assert leaked not in stored and leaked not in audit
