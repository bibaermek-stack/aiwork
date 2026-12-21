"""HTTP API for the dashboard (human operator). Bound to 127.0.0.1 by default.

Security model:
  * every /api route needs the API token (Bearer or X-API-Key) unless ALLOW_INSECURE_NO_AUTH=true (dev only);
  * human-only operations use a `human` actor — the holder of the token IS the operator;
  * /webhooks/whatsapp is protected by Meta's HMAC signature instead (and refuses to run without an app secret).
"""

from __future__ import annotations

import hmac
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import __version__
from .actors import Actor, HumanRequired, operator
from .agents.registration import RegistrationAgent
from .agents.supervisor import SupervisorAgent
from .app import AppContext, build_app
from .config import Settings, get_settings
from .enums import (
    CandidateStatus,
    Channel,
    InterviewKind,
    InterviewStatus,
    KBCategory,
    Mode,
    OutboxKind,
    SystemState,
)
from .http_limits import BodyLimitMiddleware
from .integrations.whatsapp import parse_webhook, verify_signature
from .kb import seed as kb_seed
from .kb import service as kb
from .kb import whatsapp_import
from .models import Candidate, Supervisor
from .services import alerts as alert_svc
from .services import audit as audit_svc
from .services import candidates as cand_svc
from .services import deadlines, delivery, health, interviews, ops, pipeline, stats, supervisors
from .services import outbox as outbox_svc
from .services import tasks as task_svc
from .services.pipeline import InvalidTransition

NAME_RE = re.compile(r"[^\w .\-]", re.UNICODE)


# ------------------------------------------------------------------------------------------ request models


class CandidateIn(BaseModel):
    candidate_id: str | None = None
    full_name: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=40)
    kaspi_external_id: str | None = Field(None, max_length=100)
    city: str | None = Field(None, max_length=100)
    vehicle_type: str | None = Field(None, max_length=40)
    language: str | None = Field(None, max_length=8)
    notes: str | None = Field(None, max_length=2000)


class InboxIn(BaseModel):
    text: str = Field("", max_length=4000)
    kaspi_candidate_id: str | None = Field(None, max_length=100)
    name: str | None = Field(None, max_length=200)
    phone: str | None = Field(None, max_length=40)
    city: str | None = Field(None, max_length=100)


class KaspiTimerIn(BaseModel):
    hours_left: float = Field(..., ge=0, le=720, description="Hours left according to the countdown in the Kaspi app")


class StatusIn(BaseModel):
    status: CandidateStatus
    note: str = Field("", max_length=500)


class AttendanceIn(BaseModel):
    status: InterviewStatus


class InterviewIn(BaseModel):
    when: str
    location: str | None = Field(None, max_length=300)
    kind: InterviewKind = InterviewKind.OFFICE


class DraftIn(BaseModel):
    text: str = Field(..., min_length=1, max_length=1500)
    channel: Channel = Channel.KASPI


class ApproveIn(BaseModel):
    edited_body: str | None = Field(None, max_length=1500)


class ReasonIn(BaseModel):
    reason: str = Field("", max_length=500)


class RequeueIn(BaseModel):
    confirm_not_delivered: bool = False


class KBIn(BaseModel):
    category: KBCategory
    title: str = Field(..., min_length=3, max_length=300)
    answer: str = Field(..., min_length=3, max_length=3000)
    language: str = Field("ru", max_length=8)
    keywords: str = Field("", max_length=500)
    volatile: bool = False
    valid_until: str | None = None
    source: str | None = Field(None, max_length=300)


class KBPatch(BaseModel):
    category: KBCategory | None = None
    title: str | None = Field(None, max_length=300)
    answer: str | None = Field(None, max_length=3000)
    language: str | None = Field(None, max_length=8)
    keywords: str | None = Field(None, max_length=500)
    volatile: bool | None = None
    valid_until: str | None = None
    source: str | None = Field(None, max_length=300)


class VerifyIn(BaseModel):
    ttl_days: int | None = Field(None, ge=1, le=365)
    valid_until: str | None = None


class ImportIn(BaseModel):
    text: str = Field(..., min_length=10, max_length=5_000_000)
    source_name: str = Field("chat-export", max_length=100)
    staff: list[str] = []
    dry_run: bool = True


class ModeIn(BaseModel):
    mode: Mode


class LiveIn(BaseModel):
    on: bool


class AutoKindsIn(BaseModel):
    mode: Mode
    kinds: list[str]


class SlotsIn(BaseModel):
    days: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5])
    times: list[str] = Field(..., min_length=1)
    location: str = Field("", max_length=300)
    horizon_days: int = Field(7, ge=1, le=30)
    capacity: int = Field(3, ge=1, le=50)
    max_offers: int = Field(3, ge=1, le=6)
    min_lead_hours: int = Field(2, ge=0, le=72)


class RegLinkIn(BaseModel):
    url: str = Field(..., max_length=500)
    confirmed_by: str = Field(..., min_length=2, max_length=100)


class SupervisorIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=120)
    phone: str = Field(..., max_length=40)
    city: str | None = Field(None, max_length=100)


class GapResolveIn(BaseModel):
    entry_id: int | None = None


# ------------------------------------------------------------------------------------------ app factory


def create_api(ctx: AppContext | None = None, *, static_dir: Path | None = None) -> FastAPI:
    ctx = ctx or build_app()
    cfg: Settings = ctx.settings
    if not cfg.api_token and not cfg.allow_insecure_no_auth:
        raise RuntimeError("API_TOKEN is not set. Generate one (see README) or set ALLOW_INSECURE_NO_AUTH=true for local dev only.")

    api = FastAPI(title="Courier Recruiting Agent", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
    api.state.ctx = ctx
    api.add_middleware(BodyLimitMiddleware, default_max=cfg.max_request_bytes, overrides={"/api/kb/import-file": 32_000_000})
    api.add_middleware(
        CORSMiddleware, allow_origins=cfg.cors_origin_list, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Operator"], allow_credentials=False,
    )

    @api.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    # ---- auth ----
    def auth(request: Request, authorization: str | None = Header(None), x_api_key: str | None = Header(None)) -> None:
        if cfg.allow_insecure_no_auth and not cfg.api_token:
            return
        supplied = x_api_key or (authorization[7:] if authorization and authorization.lower().startswith("bearer ") else "")
        if not supplied or not hmac.compare_digest(supplied.encode(), cfg.api_token.encode()):
            raise HTTPException(401, "Invalid or missing API token", headers={"WWW-Authenticate": "Bearer"})

    def who(x_operator: str | None = Header(None)) -> Actor:
        # Browsers can only send Latin-1 header values, so the dashboard percent-encodes the name (e.g. Кирилл/Қазақша).
        raw = unquote(x_operator[:300]) if x_operator else "operator"
        name = NAME_RE.sub("", raw)[:40].strip() or "operator"
        return operator(name)

    deps = [Depends(auth)]

    def wrap(fn):  # type: ignore[no-untyped-def]
        """Map domain errors to clean HTTP errors without leaking internals."""
        import functools

        @functools.wraps(fn)
        def inner(*a, **kw):  # type: ignore[no-untyped-def]
            try:
                return fn(*a, **kw)
            except HumanRequired as e:
                raise HTTPException(403, str(e)) from e
            except PermissionError as e:
                raise HTTPException(403, str(e)) from e
            except LookupError as e:
                raise HTTPException(404, str(e)) from e
            except (ValueError, InvalidTransition, kb.KBError) as e:
                raise HTTPException(409 if isinstance(e, InvalidTransition) else 422, str(e)) from e

        return inner

    # ------------------------------------------------------------------------------------ open endpoints
    @api.get("/api/ping")
    def ping() -> dict[str, Any]:
        return {"ok": True, "version": __version__}

    # ------------------------------------------------------------------------------------ overview
    @api.get("/api/overview", dependencies=deps)
    @wrap
    def overview() -> dict[str, Any]:
        with ctx.db.session() as s:
            alive, age = health.worker_alive(ctx)
            return {
                "stats": stats.overview(s),
                "agents": stats.agent_status(s, cfg.heartbeat_stale_seconds),
                "queue": task_svc.counts(s),
                "system": {
                    "mode": ctx.runtime.mode(s).value, "state": ctx.runtime.state(s).value,
                    "emergency_stop": ctx.runtime.emergency_stop(s), "live_armed": ctx.runtime.live_sending(s),
                    "live_env_key": cfg.allow_live_sending, "worker_alive": alive, "worker_age": age,
                    "kaspi": ctx.kaspi.name, "whatsapp": ctx.whatsapp.name,
                    "whatsapp_transmits_externally": ctx.whatsapp.transmits_externally,
                },
                "pending": stats.pending_tasks(s, 30, cfg),
                "deadlines": deadlines.summary(s, cfg, limit=20),
                "alerts": [{"id": a.id, "key": a.key, "level": a.level, "message": a.message, "created_at": ops.iso(a.created_at)}
                           for a in alert_svc.open_alerts(s, 20)],
            }

    @api.get("/api/stats/daily", dependencies=deps)
    @wrap
    def daily() -> dict[str, Any]:
        return SupervisorAgent(ctx).statistics()

    @api.get("/api/pending", dependencies=deps)
    @wrap
    def pending() -> list[dict[str, Any]]:
        with ctx.db.session() as s:
            return [{**i, "created_at": ops.iso(i.get("created_at"))} for i in stats.pending_tasks(s, 200, cfg)]

    @api.get("/api/health", dependencies=deps)
    @wrap
    def full_health() -> dict[str, Any]:
        return health.check_system_health(ctx)

    @api.get("/api/activity", dependencies=deps)
    @wrap
    def activity(after_id: int | None = None, limit: int = Query(60, ge=1, le=300)) -> list[dict[str, Any]]:
        with ctx.db.session() as s:
            return ops.audit_view(audit_svc.recent(s, limit, after_id))

    # ------------------------------------------------------------------------------------ candidates
    @api.get("/api/candidates", dependencies=deps)
    @wrap
    def list_candidates(status: str | None = None, q: str | None = None, limit: int = Query(50, ge=1, le=200),
                        offset: int = Query(0, ge=0)) -> dict[str, Any]:
        with ctx.db.session() as s:
            return ops.list_candidates(s, status=status, q=q, limit=limit, offset=offset, cfg=cfg)

    @api.get("/api/candidates/{cid}", dependencies=deps)
    @wrap
    def candidate(cid: str) -> dict[str, Any]:
        with ctx.db.session() as s:
            return ops.candidate_detail(s, cid, cfg=cfg)

    @api.post("/api/candidates", dependencies=deps)
    @wrap
    def upsert(body: CandidateIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            res = cand_svc.upsert_candidate(s, actor, **body.model_dump())
            return {"created": res.created, "matched_by": res.matched_by, "warnings": res.warnings,
                    "duplicate_flags": [d.id for d in res.duplicate_flags], "candidate": ops.candidate_view(res.candidate)}

    @api.get("/api/deadlines", dependencies=deps)
    @wrap
    def reply_deadlines(limit: int = Query(200, ge=1, le=500)) -> dict[str, Any]:
        """Candidates still waiting for a first Kaspi reply, most urgent first (an ESTIMATE of Kaspi's own timer)."""
        with ctx.db.session() as s:
            return deadlines.summary(s, cfg, limit=limit)

    @api.post("/api/candidates/{cid}/kaspi-timer", dependencies=deps)
    @wrap
    def sync_kaspi_timer(cid: str, body: KaspiTimerIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        """The operator copies the countdown shown in the Kaspi app, so our timer follows Kaspi's real one."""
        with ctx.db.session() as s:
            c = cand_svc.require(s, cid)
            d = deadlines.set_remaining(s, cfg, c, body.hours_left, actor)
            return {"candidate_id": cid, "reply_deadline": d.view()}

    @api.post("/api/inbox", dependencies=deps)
    @wrap
    def inbox(body: InboxIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        if not (body.kaspi_candidate_id or body.phone or body.name):
            raise ValueError("Provide at least a Kaspi candidate id, a phone number or a name")
        return ops.record_inbox_message(ctx, text=body.text, kaspi_candidate_id=body.kaspi_candidate_id, name=body.name,
                                        phone=body.phone, city=body.city, actor=actor)

    @api.post("/api/candidates/{cid}/status", dependencies=deps)
    @wrap
    def set_status(cid: str, body: StatusIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            c = cand_svc.require(s, cid)
            if body.status == CandidateStatus.REGISTERED:
                raise ValueError("Use the 'confirm registration' action: it records who confirmed it")
            if CandidateStatus(c.status) == CandidateStatus.NEEDS_HUMAN_REVIEW:
                pipeline.resolve_review(s, c, body.status, actor, body.note)
            else:
                pipeline.transition(s, c, body.status, actor, body.note or "set by operator")
            return ops.candidate_view(c)

    @api.post("/api/candidates/{cid}/confirm-registration", dependencies=deps)
    @wrap
    def confirm_registration(cid: str, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            c = cand_svc.require(s, cid)
            pipeline.confirm_registration(s, c, actor)
            out = ops.candidate_view(c)
        RegistrationAgent(ctx).report_registered()
        return out

    @api.post("/api/candidates/{cid}/prepare-report", dependencies=deps)
    @wrap
    def prepare_report(cid: str) -> dict[str, Any]:
        """(Re)draft the supervisor report for one courier. Without a human-confirmed registration it is only a BLOCKED preview."""
        d = RegistrationAgent(ctx).prepare_report(cid)
        return {"outbox_id": d.id, "state": d.state, "recipient": ops.mask_phone(d.recipient), "body": d.body,
                "risk_flags": d.risk_flags, "decision_reason": d.decision_reason}

    @api.post("/api/candidates/{cid}/attendance", dependencies=deps)
    @wrap
    def attendance(cid: str, body: AttendanceIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            c = cand_svc.require(s, cid)
            interviews.record_attendance(s, c, body.status, actor)
            return ops.candidate_view(c)

    @api.post("/api/candidates/{cid}/interview", dependencies=deps)
    @wrap
    def schedule(cid: str, body: InterviewIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            c = cand_svc.require(s, cid)
            iv = interviews.schedule_interview(s, c, ops.parse_when(body.when, cfg.timezone), actor,
                                               kind=body.kind, location=body.location)
            return ops.interview_view(iv)

    @api.post("/api/candidates/{cid}/draft", dependencies=deps)
    @wrap
    def draft(cid: str, body: DraftIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            return ops.outbox_view(ops.create_draft(ctx, s, cid, body.text, actor, channel=body.channel))

    @api.post("/api/candidates/{cid}/reprocess", dependencies=deps)
    @wrap
    def reprocess(cid: str) -> dict[str, Any]:
        with ctx.db.session() as s:
            cand_svc.require(s, cid)
            t = task_svc.enqueue(s, "process_candidate", {"candidate_id": cid})
            return {"task_id": t.id if t else None}

    @api.get("/api/duplicates", dependencies=deps)
    @wrap
    def duplicates() -> list[dict[str, Any]]:
        with ctx.db.session() as s:
            out = []
            for d in cand_svc.open_duplicate_flags(s):
                a, b = s.get(Candidate, d.candidate_id), s.get(Candidate, d.other_candidate_id)
                out.append({"id": d.id, "reason": d.reason, "score": d.score,
                            "a": ops.candidate_view(a) if a else None, "b": ops.candidate_view(b) if b else None})
            return out

    @api.post("/api/duplicates/{flag_id}/dismiss", dependencies=deps)
    @wrap
    def dismiss_dup(flag_id: int, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            cand_svc.dismiss_duplicate(s, flag_id, actor)
            return {"ok": True}

    @api.post("/api/duplicates/merge", dependencies=deps)
    @wrap
    def merge(keep_id: str, drop_id: str, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            return ops.candidate_view(cand_svc.merge_candidates(s, keep_id, drop_id, actor))

    # ------------------------------------------------------------------------------------ outbox
    @api.get("/api/outbox", dependencies=deps)
    @wrap
    def outbox_list(state: list[str] | None = Query(None), limit: int = Query(100, ge=1, le=300)) -> list[dict[str, Any]]:
        if state and not set(state) <= ops.ALLOWED_OUTBOX_STATES:
            raise ValueError("Unknown outbox state")
        with ctx.db.session() as s:
            return ops.list_outbox(s, state, limit, cfg)

    @api.post("/api/outbox/{oid}/approve", dependencies=deps)
    @wrap
    def approve(oid: int, body: ApproveIn | None = None, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            row = outbox_svc.approve(s, oid, actor, edited_body=body.edited_body if body else None)
            return ops.outbox_view(row)  # the worker's delivery job picks it up within about a second

    @api.post("/api/outbox/{oid}/reject", dependencies=deps)
    @wrap
    def reject(oid: int, body: ReasonIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            return ops.outbox_view(outbox_svc.reject(s, oid, actor, body.reason))

    @api.post("/api/outbox/{oid}/cancel", dependencies=deps)
    @wrap
    def cancel(oid: int, body: ReasonIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            return ops.outbox_view(outbox_svc.cancel(s, oid, actor, body.reason))

    @api.post("/api/outbox/{oid}/confirm-sent", dependencies=deps)
    @wrap
    def confirm_sent(oid: int, actor: Actor = Depends(who)) -> dict[str, Any]:
        """The operator attests the text was really sent (pasted into Kaspi / sent via wa.me / UNKNOWN verified)."""
        with ctx.db.session() as s:
            return ops.outbox_view(delivery.confirm_manual_sent(ctx, s, oid, actor))

    @api.post("/api/outbox/{oid}/requeue", dependencies=deps)
    @wrap
    def requeue(oid: int, body: RequeueIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            row = outbox_svc.requeue(s, oid, actor, confirm_not_delivered=body.confirm_not_delivered)
            return ops.outbox_view(row)

    # ------------------------------------------------------------------------------------ knowledge base
    @api.get("/api/kb", dependencies=deps)
    @wrap
    def kb_list(status: str | None = None, category: str | None = None, q: str | None = None) -> list[dict[str, Any]]:
        with ctx.db.session() as s:
            return ops.list_kb(s, status=status, category=category, q=q)

    @api.get("/api/kb/stats", dependencies=deps)
    @wrap
    def kb_stats() -> dict[str, Any]:
        with ctx.db.session() as s:
            return {**kb.stats(s), "expiring": [ops.kb_view(e) for e in kb.expiring(s, 7)]}

    @api.get("/api/kb/gaps", dependencies=deps)
    @wrap
    def kb_gaps() -> list[dict[str, Any]]:
        with ctx.db.session() as s:
            return [{"id": g.id, "question": g.question, "language": g.language, "count": g.count,
                     "updated_at": ops.iso(g.updated_at)} for g in kb.open_gaps(s)]

    @api.post("/api/kb/gaps/{gid}/resolve", dependencies=deps)
    @wrap
    def kb_gap_resolve(gid: int, body: GapResolveIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            kb.resolve_gap(s, gid, actor, body.entry_id)
            return {"ok": True}

    @api.post("/api/kb", dependencies=deps)
    @wrap
    def kb_create(body: KBIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            e = kb.create_entry(
                s, actor, category=body.category, title=body.title, answer=body.answer, language=body.language,
                keywords=body.keywords, volatile=body.volatile, source=body.source or f"operator:{actor.name}",
                valid_until=ops.parse_when(body.valid_until, cfg.timezone) if body.valid_until else None,
            )
            return ops.kb_view(e)

    @api.patch("/api/kb/{eid}", dependencies=deps)
    @wrap
    def kb_update(eid: int, body: KBPatch, actor: Actor = Depends(who)) -> dict[str, Any]:
        fields = body.model_dump(exclude_unset=True)
        if fields.get("valid_until"):
            fields["valid_until"] = ops.parse_when(fields["valid_until"], cfg.timezone)
        if "category" in fields and fields["category"] is not None:
            fields["category"] = fields["category"].value
        with ctx.db.session() as s:
            return ops.kb_view(kb.update_entry(s, eid, actor, **fields))

    @api.post("/api/kb/{eid}/verify", dependencies=deps)
    @wrap
    def kb_verify(eid: int, body: VerifyIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            e = kb.verify(s, eid, actor, ttl_days=body.ttl_days,
                          valid_until=ops.parse_when(body.valid_until, cfg.timezone) if body.valid_until else None)
            return ops.kb_view(e)

    @api.post("/api/kb/{eid}/deprecate", dependencies=deps)
    @wrap
    def kb_deprecate(eid: int, body: ReasonIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            return ops.kb_view(kb.deprecate(s, eid, actor, body.reason))

    @api.post("/api/kb/seed", dependencies=deps)
    @wrap
    def kb_seed_checklist(actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            return {"created": kb_seed.seed_checklist(s, actor)}

    @api.post("/api/kb/import", dependencies=deps)
    @wrap
    def kb_import(body: ImportIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        staff = {x.strip() for x in body.staff if x.strip()} or None
        with ctx.db.session() as s:
            rep = whatsapp_import.import_export(s, actor, body.text, source_name=body.source_name, staff=staff, dry_run=body.dry_run)
            return {**rep.__dict__, "dry_run": body.dry_run}

    @api.post("/api/kb/import-file", dependencies=deps)
    async def kb_import_file(file: UploadFile, dry_run: bool = True, staff: str = "", actor: Actor = Depends(who)) -> dict[str, Any]:
        raw = await file.read(30_000_001)
        if len(raw) > 30_000_000:
            raise HTTPException(413, "File is too large (max 30 MB)")
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / (Path(file.filename or "chat.txt").name)
            p.write_bytes(raw)
            text = whatsapp_import.read_export(p)
        staff_set = {x.strip() for x in staff.split(",") if x.strip()} or None
        try:
            with ctx.db.session() as s:
                rep = whatsapp_import.import_export(s, actor, text, source_name=Path(file.filename or "chat").name,
                                                    staff=staff_set, dry_run=dry_run)
                return {**rep.__dict__, "dry_run": dry_run}
        except (ValueError, PermissionError) as e:
            raise HTTPException(422, str(e)) from e

    # ------------------------------------------------------------------------------------ settings / control
    @api.get("/api/settings", dependencies=deps)
    @wrap
    def get_settings_view() -> dict[str, Any]:
        with ctx.db.session() as s:
            return {
                "mode": ctx.runtime.mode(s).value, "state": ctx.runtime.state(s).value,
                "emergency_stop": ctx.runtime.emergency_stop(s), "live_armed": ctx.runtime.live_sending(s),
                "live_env_key": cfg.allow_live_sending,
                "auto_kinds": {m.value: sorted(ctx.runtime.auto_kinds(s, m)) for m in Mode},
                "all_kinds": sorted(k.value for k in OutboxKind),
                "interview_slots": ctx.runtime.interview_slots_config(s),
                "registration_link": ctx.runtime.registration_link(s),
                "supervisors": [{"id": r.id, "name": r.name, "phone": r.phone_e164, "city": r.city, "active": r.active}
                                for r in s.scalars(select(Supervisor))],
                "env_supervisors": [ops.mask_phone(p) for p in cfg.supervisor_phone_list],
                "config": cfg.safe_dict(), "llm": [x.__dict__ for x in ctx.llm.status()],
            }

    @api.put("/api/settings/mode", dependencies=deps)
    @wrap
    def set_mode(body: ModeIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            ctx.runtime.set_mode(s, body.mode, actor)
            return {"mode": body.mode.value}

    @api.put("/api/settings/live", dependencies=deps)
    @wrap
    def set_live(body: LiveIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            ctx.runtime.set_live_sending(s, body.on, actor)
            return {"live_armed": ctx.runtime.live_sending(s)}

    @api.put("/api/settings/auto-kinds", dependencies=deps)
    @wrap
    def set_auto_kinds(body: AutoKindsIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            ctx.runtime.set_auto_kinds(s, body.mode, body.kinds, actor)
            return {"ok": True}

    @api.put("/api/settings/interview-slots", dependencies=deps)
    @wrap
    def set_slots(body: SlotsIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        for t in body.times:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
                raise ValueError(f"Bad time '{t}', use HH:MM")
        if not set(body.days) <= {1, 2, 3, 4, 5, 6, 7}:
            raise ValueError("days must be 1..7 (Mon..Sun)")
        with ctx.db.session() as s:
            ctx.runtime.set_interview_slots_config(s, body.model_dump(), actor)
            return {"ok": True}

    @api.put("/api/settings/registration-link", dependencies=deps)
    @wrap
    def set_reg_link(body: RegLinkIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            ctx.runtime.set_registration_link(s, body.url, actor, body.confirmed_by)
            return {"ok": True}

    @api.post("/api/supervisors", dependencies=deps)
    @wrap
    def add_supervisor(body: SupervisorIn, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            r = supervisors.add_supervisor(s, actor, body.name, body.phone, body.city)
            return {"id": r.id, "name": r.name, "phone": r.phone_e164, "city": r.city}

    @api.delete("/api/supervisors/{sid}", dependencies=deps)
    @wrap
    def del_supervisor(sid: int, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            supervisors.deactivate_supervisor(s, actor, sid)
            return {"ok": True}

    @api.post("/api/system/{action}", dependencies=deps)
    @wrap
    def system_action(action: str, actor: Actor = Depends(who)) -> dict[str, Any]:
        with ctx.db.session() as s:
            if action == "start":
                ctx.runtime.set_state(s, SystemState.RUNNING, actor)
            elif action == "pause":
                ctx.runtime.set_state(s, SystemState.PAUSED, actor)
            elif action == "stop":
                ctx.runtime.set_state(s, SystemState.STOPPED, actor)
            elif action == "emergency-stop":
                ctx.runtime.trigger_emergency_stop(s, actor, "dashboard")
            elif action == "emergency-clear":
                ctx.runtime.clear_emergency_stop(s, actor)
            else:
                raise LookupError("Unknown action")
            return {"state": ctx.runtime.state(s).value, "emergency_stop": ctx.runtime.emergency_stop(s)}

    @api.post("/api/backup", dependencies=deps)
    @wrap
    def backup_now() -> dict[str, Any]:
        path = health.make_backup(ctx)
        return {"file": path.name}

    @api.post("/api/alerts/ack", dependencies=deps)
    @wrap
    def ack_alerts(alert_id: int | None = None) -> dict[str, Any]:
        with ctx.db.session() as s:
            return {"acknowledged": alert_svc.acknowledge(s, alert_id)}

    # ------------------------------------------------------------------------------------ WhatsApp webhook
    @api.get("/webhooks/whatsapp", response_class=PlainTextResponse)
    def wa_verify(request: Request) -> PlainTextResponse:
        q = request.query_params
        token = cfg.wa_webhook_verify_token
        if token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", ""), token):
            return PlainTextResponse(q.get("hub.challenge", ""))
        raise HTTPException(403, "Verification failed")

    @api.post("/webhooks/whatsapp")
    async def wa_webhook(request: Request) -> JSONResponse:
        raw = await request.body()
        if len(raw) > 1_000_000:
            raise HTTPException(413, "Payload too large")
        if not verify_signature(cfg.wa_app_secret, raw, request.headers.get("x-hub-signature-256")):
            raise HTTPException(403, "Bad signature (or WA_APP_SECRET is not configured)")
        try:
            payload = json.loads(raw)
        except ValueError as e:
            raise HTTPException(400, "Invalid JSON") from e
        inbound, statuses = parse_webhook(payload)
        updated = 0
        with ctx.db.session() as s:
            for st in statuses:
                if delivery.apply_delivery_status(s, st.message_id, st.status, st.error) is not None:
                    updated += 1
            # Inbound WhatsApp text is deliberately NOT processed: nobody can command the agent via chat.
            if inbound:
                from .services.audit import audit

                audit(s, operator("webhook"), "whatsapp.inbound_ignored", "webhook", None, count=len(inbound))
        return JSONResponse({"statuses_applied": updated, "inbound_ignored": len(inbound)})

    # ------------------------------------------------------------------------------------ static dashboard
    dist = static_dir or Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if dist.is_dir() and (dist / "index.html").exists():
        @api.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.startswith(("api/", "webhooks/")):
                raise HTTPException(404)
            target = (dist / path).resolve()
            if path and target.is_file() and dist.resolve() in target.parents:
                return FileResponse(target)
            return FileResponse(dist / "index.html")

    return api


def app_factory() -> FastAPI:  # uvicorn --factory recruiter.api:app_factory
    cfg = get_settings()
    from .logging_setup import configure_logging

    configure_logging(cfg.log_level, cfg.data_dir / "logs")
    return create_api(build_app(cfg))

