"""Candidate CRUD, duplicate detection and (human-only) merge.

Identity policy:
* Strong identifiers (Kaspi external id, phone) identify the same person -> reuse the record.
* Name-only similarity NEVER merges automatically; it creates an OPEN DuplicateFlag for a human to review.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from difflib import SequenceMatcher

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from ..actors import Actor, HumanRequired
from ..enums import CandidateStatus
from ..models import Candidate, DuplicateFlag, Message, Outbox, Task, utcnow
from ..safety import name_key, normalize_phone
from .audit import audit

NAME_SIMILARITY_FLAG = 0.88


@dataclass
class UpsertResult:
    candidate: Candidate
    created: bool
    matched_by: str | None = None  # "kaspi_id" | "phone" | None
    duplicate_flags: list[DuplicateFlag] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def get(session: Session, candidate_id: str) -> Candidate | None:
    return session.get(Candidate, candidate_id)


def require(session: Session, candidate_id: str) -> Candidate:
    cand = session.get(Candidate, candidate_id)
    if cand is None or cand.merged_into:
        # merged candidates are redirected transparently
        if cand is not None and cand.merged_into:
            target = session.get(Candidate, cand.merged_into)
            if target is not None:
                return target
        raise LookupError(f"Candidate {candidate_id} not found")
    return cand


def find_by_phone(session: Session, phone: str | None) -> Candidate | None:
    p = normalize_phone(phone)
    if not p:
        return None
    return session.scalar(select(Candidate).where(Candidate.phone_e164 == p))


def find_by_kaspi_id(session: Session, kaspi_id: str | None) -> Candidate | None:
    if not kaspi_id:
        return None
    return session.scalar(select(Candidate).where(Candidate.kaspi_external_id == kaspi_id))


def upsert_candidate(
    session: Session,
    actor: Actor,
    *,
    full_name: str | None = None,
    phone: str | None = None,
    kaspi_external_id: str | None = None,
    city: str | None = None,
    vehicle_type: str | None = None,
    language: str | None = None,
    notes: str | None = None,
    candidate_id: str | None = None,
) -> UpsertResult:
    phone_e164 = normalize_phone(phone)
    warnings: list[str] = []
    if phone and not phone_e164:
        warnings.append("Phone number could not be normalised and was ignored")

    cand: Candidate | None = None
    matched_by: str | None = None
    if candidate_id:
        cand = require(session, candidate_id)
        matched_by = "candidate_id"
    if cand is None and kaspi_external_id:
        cand = find_by_kaspi_id(session, kaspi_external_id)
        matched_by = "kaspi_id" if cand else None
    if cand is None and phone_e164:
        cand = find_by_phone(session, phone_e164)
        matched_by = "phone" if cand else None

    created = False
    if cand is None:
        cand = Candidate(
            full_name=_clean_name(full_name),
            name_key=name_key(full_name),
            city=_clean(city),
            vehicle_type=_clean(vehicle_type),
            phone_e164=phone_e164,
            kaspi_external_id=kaspi_external_id or None,
            language=language,
            notes=notes,
            next_action="Make first contact",
        )
        session.add(cand)
        session.flush()
        created = True
        audit(session, actor, "candidate.create", "candidate", cand.candidate_id, source="upsert")
    else:
        _fill_missing(session, cand, actor, warnings, full_name, phone_e164, kaspi_external_id, city, vehicle_type, language)
        if notes:
            cand.notes = (cand.notes + "\n" if cand.notes else "") + notes
        cand.updated_at = utcnow()

    flags = refresh_duplicate_flags(session, cand) if cand.full_name else []
    return UpsertResult(cand, created, matched_by, flags, warnings)


def _fill_missing(
    session: Session,
    cand: Candidate,
    actor: Actor,
    warnings: list[str],
    full_name: str | None,
    phone: str | None,
    kaspi_id: str | None,
    city: str | None,
    vehicle: str | None,
    language: str | None,
) -> None:
    """Fill empty fields; never silently overwrite a different non-empty value (warn instead)."""
    name = _clean_name(full_name)
    if name:
        if not cand.full_name:
            cand.full_name = name
            cand.name_key = name_key(name)
        elif name_key(cand.full_name) != name_key(name):
            warnings.append(f"Name differs from stored name ({cand.full_name!r} vs {name!r}); stored name kept")
    if phone and not cand.phone_e164:
        cand.phone_e164 = phone
    if kaspi_id and not cand.kaspi_external_id:
        cand.kaspi_external_id = kaspi_id
    if city and not cand.city:
        cand.city = _clean(city)
    if vehicle and not cand.vehicle_type:
        cand.vehicle_type = _clean(vehicle)
    if language and not cand.language:
        cand.language = language
    if warnings:
        audit(session, actor, "candidate.upsert.conflict", "candidate", cand.candidate_id, warnings=warnings)


def refresh_duplicate_flags(session: Session, cand: Candidate) -> list[DuplicateFlag]:
    """Create OPEN flags for other candidates with the same / very similar name. Never merges."""
    if not cand.name_key:
        return []
    rows = session.scalars(
        select(Candidate).where(
            Candidate.candidate_id != cand.candidate_id,
            Candidate.merged_into.is_(None),
            Candidate.name_key.is_not(None),
        )
    ).all()
    created: list[DuplicateFlag] = []
    for other in rows:
        if not other.name_key:
            continue
        score = 1.0 if other.name_key == cand.name_key else SequenceMatcher(None, cand.name_key, other.name_key).ratio()
        if score < NAME_SIMILARITY_FLAG:
            continue
        a, b = sorted([cand.candidate_id, other.candidate_id])
        exists = session.scalar(
            select(DuplicateFlag).where(DuplicateFlag.candidate_id == a, DuplicateFlag.other_candidate_id == b)
        )
        if exists:
            continue
        flag = DuplicateFlag(
            candidate_id=a, other_candidate_id=b,
            reason="same_name" if score == 1.0 else "similar_name", score=round(score, 3),
        )
        session.add(flag)
        created.append(flag)
    if created:
        session.flush()
    return created


def open_duplicate_flags(session: Session, candidate_id: str | None = None) -> list[DuplicateFlag]:
    q = select(DuplicateFlag).where(DuplicateFlag.status == "OPEN")
    if candidate_id:
        q = q.where(or_(DuplicateFlag.candidate_id == candidate_id, DuplicateFlag.other_candidate_id == candidate_id))
    return list(session.scalars(q.order_by(DuplicateFlag.id.desc())))


def dismiss_duplicate(session: Session, flag_id: int, actor: Actor) -> DuplicateFlag:
    if not actor.is_human:
        raise HumanRequired("Only a human can dismiss a duplicate flag")
    flag = session.get(DuplicateFlag, flag_id)
    if flag is None:
        raise LookupError("Duplicate flag not found")
    flag.status = "DISMISSED"
    audit(session, actor, "duplicate.dismiss", "duplicate_flag", flag_id)
    return flag


def merge_candidates(session: Session, keep_id: str, drop_id: str, actor: Actor) -> Candidate:
    """Human-only. Moves messages/outbox/interviews to `keep`, anonymises identifiers on `drop`."""
    if not actor.is_human:
        raise HumanRequired("Merging candidates requires a human operator")
    if keep_id == drop_id:
        raise ValueError("Cannot merge a candidate into itself")
    keep = session.get(Candidate, keep_id)
    drop = session.get(Candidate, drop_id)
    if keep is None or drop is None:
        raise LookupError("Candidate not found")
    if keep.merged_into or drop.merged_into:
        raise ValueError("Candidate already merged")
    from ..models import Interview  # local import to keep module light

    session.execute(update(Message).where(Message.candidate_id == drop_id).values(candidate_id=keep_id))
    session.execute(update(Outbox).where(Outbox.candidate_id == drop_id).values(candidate_id=keep_id))
    session.execute(update(Interview).where(Interview.candidate_id == drop_id).values(candidate_id=keep_id))
    # fill gaps on keep from drop (phone/kaspi id move over only if keep lacks them)
    for attr in ("city", "vehicle_type", "language", "full_name"):
        if not getattr(keep, attr) and getattr(drop, attr):
            setattr(keep, attr, getattr(drop, attr))
    keep.name_key = name_key(keep.full_name)
    dphone, dkaspi = drop.phone_e164, drop.kaspi_external_id
    drop.phone_e164 = None
    drop.kaspi_external_id = None
    session.flush()
    if dphone and not keep.phone_e164:
        keep.phone_e164 = dphone
    if dkaspi and not keep.kaspi_external_id:
        keep.kaspi_external_id = dkaspi
    keep.notes = ((keep.notes or "") + f"\n[merged from {drop_id}]" + (f"\n{drop.notes}" if drop.notes else "")).strip()
    drop.merged_into = keep_id
    drop.status = CandidateStatus.CLOSED.value
    drop.next_action = None
    for flag in session.scalars(
        select(DuplicateFlag).where(
            or_(DuplicateFlag.candidate_id.in_([keep_id, drop_id]), DuplicateFlag.other_candidate_id.in_([keep_id, drop_id]))
        )
    ):
        if {flag.candidate_id, flag.other_candidate_id} == {keep_id, drop_id}:
            flag.status = "MERGED"
    session.flush()
    audit(session, actor, "candidate.merge", "candidate", keep_id, merged=drop_id)
    return keep


def touch_message_times(cand: Candidate, *, inbound: bool) -> None:
    now = utcnow()
    cand.last_message_at = now
    if inbound:
        cand.last_inbound_at = now
    else:
        cand.last_outbound_at = now


def anonymize(session: Session, cand: Candidate, actor: Actor, reason: str = "retention") -> None:
    """Remove personal data (name, phone, ids, message text) while keeping aggregate facts for statistics."""
    if not actor.is_human and actor.kind != "system":
        raise HumanRequired("Anonymisation is a human/system retention action")
    cand.full_name = None
    cand.name_key = None
    cand.phone_e164 = None
    cand.kaspi_external_id = None
    cand.notes = None
    cand.anonymized = True
    session.execute(update(Message).where(Message.candidate_id == cand.candidate_id).values(text="[anonymized]"))
    session.execute(
        update(Outbox).where(Outbox.candidate_id == cand.candidate_id).values(body="[anonymized]", original_body="[anonymized]")
    )
    session.execute(update(Task).where(Task.payload["candidate_id"].as_string() == cand.candidate_id).values(payload={}))
    audit(session, actor, "candidate.anonymize", "candidate", cand.candidate_id, reason=reason)


# ----------------------------------------------------------------------------- helpers


def _clean(v: str | None) -> str | None:
    v = (v or "").strip()
    return v or None


def _clean_name(v: str | None) -> str | None:
    v = " ".join((v or "").split())
    return v or None
