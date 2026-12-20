"""Health check, heartbeats and local backups. Reports only what is actually verified — nothing is claimed as
'working' unless this process has checked it."""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from ..app import AppContext
from ..kb import service as kb
from ..models import Heartbeat, utcnow
from . import stats
from . import tasks as task_svc

log = logging.getLogger("recruiter.health")
BACKUP_PREFIX = "recruiter-"


# ------------------------------------------------------------------------------------------ heartbeat


def beat(app: AppContext, component: str, status: str = "ok", detail: dict | None = None) -> None:
    with app.db.session() as s:
        row = s.get(Heartbeat, component)
        if row is None:
            s.add(Heartbeat(component=component, ts=utcnow(), status=status, detail=detail or {}))
        else:
            row.ts, row.status, row.detail = utcnow(), status, detail or {}


def worker_alive(app: AppContext) -> tuple[bool, float | None]:
    with app.db.session() as s:
        row = s.get(Heartbeat, "worker")
        if row is None:
            return False, None
        age = (utcnow() - row.ts).total_seconds()
    return age <= app.settings.heartbeat_stale_seconds, round(age, 1)


# ------------------------------------------------------------------------------------------ backup


def list_backups(backup_dir: Path) -> list[Path]:
    return sorted(backup_dir.glob(f"{BACKUP_PREFIX}*.db"), key=lambda p: p.stat().st_mtime)


def make_backup(app: AppContext, *, now: datetime | None = None) -> Path:
    """Consistent online SQLite backup + rotation (keeps `backup_keep` newest)."""
    cfg = app.settings
    now = now or utcnow()
    dest = cfg.backup_dir / f"{BACKUP_PREFIX}{now:%Y%m%d-%H%M%S}.db"
    app.db.backup_to(dest)
    backups = list_backups(cfg.backup_dir)
    for old in backups[: max(0, len(backups) - cfg.backup_keep)]:
        try:
            old.unlink()
        except OSError:  # pragma: no cover
            log.warning("Could not delete old backup %s", old)
    return dest


def last_backup_age_hours(app: AppContext) -> float | None:
    backups = list_backups(app.settings.backup_dir) if app.settings.backup_dir.exists() else []
    if not backups:
        return None
    ts = datetime.fromtimestamp(backups[-1].stat().st_mtime)
    return round((datetime.now() - ts).total_seconds() / 3600, 2)


def backup_due(app: AppContext) -> bool:
    age = last_backup_age_hours(app)
    return age is None or age >= app.settings.backup_interval_hours


# ------------------------------------------------------------------------------------------ health report


def check_system_health(app: AppContext) -> dict[str, object]:
    cfg = app.settings
    report: dict[str, object] = {"checked_at": utcnow().isoformat(), "problems": [], "warnings": []}
    problems: list[str] = report["problems"]  # type: ignore[assignment]
    warnings: list[str] = report["warnings"]  # type: ignore[assignment]

    db_ok = app.db.ping()
    integrity = app.db.integrity_ok() if db_ok else False
    report["database"] = {"reachable": db_ok, "integrity_ok": integrity, "kind": "sqlite" if app.db.is_sqlite else "postgres"}
    if not db_ok:
        problems.append("Database is not reachable")
        report["status"] = "down"
        return report
    if not integrity:
        problems.append("Database integrity check failed — restore from backup")

    with app.db.session() as s:
        report["system"] = {
            "mode": app.runtime.mode(s).value,
            "state": app.runtime.state(s).value,
            "emergency_stop": app.runtime.emergency_stop(s),
            "live_sending_armed": app.runtime.live_sending(s),
            "live_key_env": cfg.allow_live_sending,
        }
        report["queue"] = task_svc.counts(s)
        report["agents"] = stats.agent_status(s, cfg.heartbeat_stale_seconds)
        ov = stats.overview(s)
        report["counters"] = {k: ov[k] for k in ("pending_approval", "manual_send_required", "unknown_delivery", "failed_messages", "open_alerts", "kb_gaps")}
        report["knowledge_base"] = kb.stats(s)
        if kb.expiring(s, 3):
            warnings.append("Some verified knowledge entries are expired or expiring within 3 days")

    alive, age = worker_alive(app)
    report["worker"] = {"alive": alive, "heartbeat_age_seconds": age}
    if not alive:
        warnings.append("Worker heartbeat is stale or missing — messages are not being processed")

    report["llm"] = [asdict(x) for x in app.llm.status()]
    for st in app.llm.status():
        if st.state == "open":
            warnings.append(f"LLM provider '{st.name}' is temporarily disabled by the circuit breaker")

    report["kaspi"] = app.kaspi.health()
    report["whatsapp"] = app.whatsapp.health()
    report["backup"] = {"last_backup_age_hours": last_backup_age_hours(app), "dir": str(cfg.backup_dir), "keep": cfg.backup_keep}
    age_b = report["backup"]["last_backup_age_hours"]  # type: ignore[index]
    if age_b is None:
        warnings.append("No local backup exists yet")
    elif age_b > cfg.backup_interval_hours * 3:
        warnings.append("The last backup is old")

    ctr = report.get("counters", {})
    if ctr.get("unknown_delivery"):  # type: ignore[union-attr]
        problems.append("There are messages with UNKNOWN delivery — check the chat and reconcile")
    if report["system"]["emergency_stop"]:  # type: ignore[index]
        problems.append("EMERGENCY STOP is active")

    report["capabilities"] = {
        "kaspi_official_api": False,
        "kaspi_read": f"{app.kaspi.name} (operator imports / mock)",
        "kaspi_send": "manual: operator copies the approved text into the Kaspi chat",
        "whatsapp_auto_send": bool(app.whatsapp.can_send_automatically and app.whatsapp.transmits_externally),
        "whatsapp_provider": app.whatsapp.name,
        "note": "Real Kaspi/WhatsApp/LLM connections are not claimed unless configured and tested by the operator.",
    }
    report["status"] = "down" if problems and not integrity else ("degraded" if problems or warnings else "ok")
    return report


def stale_since(app: AppContext, component: str) -> timedelta | None:
    with app.db.session() as s:
        row = s.scalar(select(Heartbeat).where(Heartbeat.component == component))
        return None if row is None else utcnow() - row.ts
