"""Runtime settings stored in DB (mode, system state, emergency stop, live toggle, per-mode auto kinds)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..actors import Actor
from ..config import Settings
from ..enums import Mode, OutboxKind, SystemState
from ..models import Setting
from .audit import audit

K_MODE = "mode"
K_STATE = "system_state"
K_EMERGENCY = "emergency_stop"
K_LIVE = "live_sending"
K_AUTO_KINDS = "auto_kinds"
K_INTERVIEW_SLOTS = "interview_slots"
K_REG_LINK_APPROVED = "registration_link_ok"

# Message kinds that may be sent without a human click, per mode (operator can tighten/loosen in dashboard).
DEFAULT_AUTO_KINDS: dict[str, list[str]] = {
    Mode.MANUAL.value: [],
    Mode.SEMI_AUTO.value: [
        OutboxKind.GREETING_ASK_INFO.value,
        OutboxKind.ASK_FIELD.value,
        OutboxKind.FAQ_ANSWER.value,
        OutboxKind.JOB_CONDITIONS.value,
        OutboxKind.REGISTRATION_HELP.value,
        OutboxKind.SAFETY_NOTICE.value,
        OutboxKind.ESCALATION_ACK.value,
        OutboxKind.CLOSING.value,
    ],
    Mode.AUTO.value: [
        OutboxKind.GREETING_ASK_INFO.value,
        OutboxKind.ASK_FIELD.value,
        OutboxKind.FAQ_ANSWER.value,
        OutboxKind.JOB_CONDITIONS.value,
        OutboxKind.INTERVIEW_PROPOSAL.value,
        OutboxKind.INTERVIEW_CONFIRMATION.value,
        OutboxKind.INTERVIEW_REMINDER.value,
        OutboxKind.REGISTRATION_LINK.value,
        OutboxKind.REGISTRATION_HELP.value,
        OutboxKind.FOLLOW_UP.value,
        OutboxKind.SAFETY_NOTICE.value,
        OutboxKind.ESCALATION_ACK.value,
        OutboxKind.CLOSING.value,
        OutboxKind.SUPERVISOR_REPORT.value,
        OutboxKind.OPERATOR_ALERT.value,
    ],
}
# CUSTOM (free-form) text is NEVER auto-sent in any mode.
NEVER_AUTO = {OutboxKind.CUSTOM.value}


def get(session: Session, key: str, default: Any = None) -> Any:
    row = session.get(Setting, key)
    return row.value if row is not None else default


def put(session: Session, key: str, value: Any) -> None:
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value
    session.flush()


class RuntimeSettings:
    """Typed accessors; every mutation is audited."""

    def __init__(self, settings: Settings):
        self.cfg = settings

    # ---- mode ----
    def mode(self, session: Session) -> Mode:
        return Mode(get(session, K_MODE, self.cfg.default_mode))

    def set_mode(self, session: Session, mode: Mode, actor: Actor) -> None:
        old = self.mode(session)
        put(session, K_MODE, mode.value)
        audit(session, actor, "mode.change", "setting", K_MODE, old=old.value, new=mode.value)

    # ---- system state ----
    def state(self, session: Session) -> SystemState:
        return SystemState(get(session, K_STATE, SystemState.RUNNING.value))

    def set_state(self, session: Session, state: SystemState, actor: Actor) -> None:
        if self.emergency_stop(session) and state == SystemState.RUNNING:
            raise PermissionError("Emergency stop is active: clear it explicitly first")
        old = self.state(session)
        put(session, K_STATE, state.value)
        audit(session, actor, "system.state", "setting", K_STATE, old=old.value, new=state.value)

    # ---- emergency stop ----
    def emergency_stop(self, session: Session) -> bool:
        return bool(get(session, K_EMERGENCY, False))

    def trigger_emergency_stop(self, session: Session, actor: Actor, reason: str = "") -> None:
        put(session, K_EMERGENCY, True)
        put(session, K_STATE, SystemState.STOPPED.value)
        audit(session, actor, "emergency_stop.on", "setting", K_EMERGENCY, reason=reason)

    def clear_emergency_stop(self, session: Session, actor: Actor) -> None:
        if not actor.is_human:
            raise PermissionError("Only a human operator can clear the emergency stop")
        put(session, K_EMERGENCY, False)
        put(session, K_STATE, SystemState.PAUSED.value)  # resume deliberately, via Start
        audit(session, actor, "emergency_stop.off", "setting", K_EMERGENCY)

    # ---- live sending (two-key arming) ----
    def live_sending(self, session: Session) -> bool:
        return bool(self.cfg.allow_live_sending and get(session, K_LIVE, False))

    def set_live_sending(self, session: Session, on: bool, actor: Actor) -> None:
        if not actor.is_human:
            raise PermissionError("Only a human operator can arm live sending")
        if on and not self.cfg.allow_live_sending:
            raise PermissionError("ALLOW_LIVE_SENDING=true is not set in the server environment (.env)")
        put(session, K_LIVE, on)
        audit(session, actor, "live_sending.set", "setting", K_LIVE, value=on)

    # ---- auto kinds ----
    def auto_kinds(self, session: Session, mode: Mode | None = None) -> set[str]:
        mode = mode or self.mode(session)
        stored = get(session, K_AUTO_KINDS, {}) or {}
        kinds = set(stored.get(mode.value, DEFAULT_AUTO_KINDS[mode.value]))
        return kinds - NEVER_AUTO

    def set_auto_kinds(self, session: Session, mode: Mode, kinds: list[str], actor: Actor) -> None:
        if not actor.is_human:
            raise PermissionError("Only a human operator can change auto-send policy")
        valid = {k.value for k in OutboxKind} - NEVER_AUTO
        bad = set(kinds) - valid
        if bad:
            raise ValueError(f"Unknown or non-automatable kinds: {sorted(bad)}")
        stored = dict(get(session, K_AUTO_KINDS, {}) or {})
        stored[mode.value] = sorted(set(kinds))
        put(session, K_AUTO_KINDS, stored)
        audit(session, actor, "policy.auto_kinds", "setting", mode.value, kinds=sorted(set(kinds)))

    # ---- interview availability: {"days":[1..7], "times":["11:00"], "location": "...", "horizon_days": 7} ----
    def interview_slots_config(self, session: Session) -> dict[str, Any] | None:
        return get(session, K_INTERVIEW_SLOTS)

    def set_interview_slots_config(self, session: Session, cfg: dict[str, Any], actor: Actor) -> None:
        if not actor.is_human:
            raise PermissionError("Only a human operator can change interview availability")
        put(session, K_INTERVIEW_SLOTS, cfg)
        audit(session, actor, "interview_slots.set", "setting", K_INTERVIEW_SLOTS, cfg=cfg)

    # ---- registration link: only a supervisor-confirmed link may ever be sent to candidates ----
    def registration_link(self, session: Session) -> str | None:
        data = get(session, K_REG_LINK_APPROVED)
        return data.get("url") if isinstance(data, dict) and data.get("url") else None

    def set_registration_link(self, session: Session, url: str, actor: Actor, confirmed_by: str = "") -> None:
        if not actor.is_human:
            raise PermissionError("Only a human operator can set the registration link")
        url = url.strip()
        if not url.lower().startswith("https://"):
            raise ValueError("Registration link must be an https:// URL")
        put(session, K_REG_LINK_APPROVED, {"url": url, "confirmed_by": confirmed_by or actor.name})
        audit(session, actor, "registration_link.set", "setting", K_REG_LINK_APPROVED, confirmed_by=confirmed_by or actor.name)
