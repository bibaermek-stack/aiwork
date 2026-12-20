"""Who may receive supervisor reports / operator alerts. Everything else is refused."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..actors import Actor, HumanRequired
from ..config import Settings
from ..models import Supervisor
from ..safety import normalize_phone
from .audit import audit


def allowed_supervisor_phones(session: Session, cfg: Settings) -> list[str]:
    phones = [normalize_phone(p) for p in cfg.supervisor_phone_list]
    phones += [s.phone_e164 for s in session.scalars(select(Supervisor).where(Supervisor.active.is_(True)))]
    return sorted({p for p in phones if p})


def allowed_operator_phones(cfg: Settings) -> list[str]:
    p = normalize_phone(cfg.operator_phone) if cfg.operator_phone else None
    return [p] if p else []


def supervisor_for_city(session: Session, cfg: Settings, city: str | None) -> str | None:
    """Pick the supervisor for a city; fall back to a city-less (default) one, then the .env allow-list."""
    rows = list(session.scalars(select(Supervisor).where(Supervisor.active.is_(True)).order_by(Supervisor.id)))
    if city:
        for r in rows:
            if r.city and r.city.casefold() == city.strip().casefold():
                return r.phone_e164
    for r in rows:
        if not r.city:
            return r.phone_e164
    env = [normalize_phone(p) for p in cfg.supervisor_phone_list]
    env = [p for p in env if p]
    return env[0] if env else (rows[0].phone_e164 if rows else None)


def add_supervisor(session: Session, actor: Actor, name: str, phone: str, city: str | None = None) -> Supervisor:
    if not actor.is_human:
        raise HumanRequired("Only a human can add a report recipient")
    e164 = normalize_phone(phone)
    if not e164:
        raise ValueError("Invalid phone number")
    existing = session.scalar(select(Supervisor).where(Supervisor.phone_e164 == e164))
    if existing:
        existing.active, existing.name, existing.city = True, name.strip(), (city or None)
        row = existing
    else:
        row = Supervisor(name=name.strip(), phone_e164=e164, city=city or None)
        session.add(row)
    session.flush()
    audit(session, actor, "supervisor.add", "supervisor", row.id, city=city)
    return row


def deactivate_supervisor(session: Session, actor: Actor, supervisor_id: int) -> None:
    if not actor.is_human:
        raise HumanRequired("Only a human can remove a report recipient")
    row = session.get(Supervisor, supervisor_id)
    if row is None:
        raise LookupError("Supervisor not found")
    row.active = False
    session.flush()
    audit(session, actor, "supervisor.deactivate", "supervisor", supervisor_id)
