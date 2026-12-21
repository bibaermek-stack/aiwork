"""Knowledge-base service: CRUD, human verification workflow, expiry, retrieval, gap queue.

Rules
-----
* Only `VERIFIED`, non-expired entries are ever used to answer a candidate. DRAFT (e.g. imported from chat) is not.
* Verification is a human action (`HumanRequired` for agents/MCP).
* Editing the content of a VERIFIED entry sends it back to DRAFT: changed facts must be re-verified.
* `volatile` entries (money, schedules, conditions) get a `valid_until` on verification and silently drop out of
  answers after it passes, so stale prices are never presented as current.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..actors import Actor, HumanRequired
from ..enums import KBCategory, KBStatus
from ..models import KnowledgeEntry, KnowledgeGap, utcnow
from ..safety import detect_injection, redact_secrets
from .retriever import Doc, NgramRetriever, normalize

PLACEHOLDER_MARK = "⚠ TODO"
DEFAULT_VOLATILE_TTL_DAYS = 30
_CONTENT_FIELDS = {"title", "answer", "keywords", "category", "language"}


class KBError(ValueError):
    pass


@dataclass
class Hit:
    entry_id: int
    category: str
    language: str
    title: str
    answer: str
    score: float
    volatile: bool


def _audit(session: Session, actor: Actor, action: str, entry: KnowledgeEntry, **details: object) -> None:
    from ..services.audit import audit

    audit(session, actor, action, "kb", entry.id, **details)


def _clean_text(text: str) -> str:
    clean, _ = redact_secrets(text, strict=False)
    return clean.strip()


def create_entry(
    session: Session,
    actor: Actor,
    *,
    category: KBCategory | str,
    title: str,
    answer: str,
    language: str = "ru",
    keywords: str = "",
    key: str | None = None,
    volatile: bool = False,
    valid_until: datetime | None = None,
    source: str | None = None,
    source_excerpt: str | None = None,
) -> KnowledgeEntry:
    """Create a DRAFT entry. Nothing created here is used until a human verifies it."""
    title, answer = _clean_text(title), _clean_text(answer)
    if not title or not answer:
        raise KBError("title and answer are required")
    if detect_injection(title) or detect_injection(answer):
        raise KBError("Entry text looks like an instruction aimed at the AI (prompt injection); refusing to store")
    cat = KBCategory(category).value
    entry = KnowledgeEntry(
        category=cat,
        language=language,
        title=title,
        answer=answer,
        keywords=keywords,
        key=key,
        status=KBStatus.DRAFT.value,
        volatile=volatile,
        valid_until=valid_until,
        source=source,
        source_excerpt=source_excerpt,
    )
    session.add(entry)
    session.flush()
    _audit(session, actor, "kb.create", entry, category=cat, source=source)
    return entry


def get(session: Session, entry_id: int) -> KnowledgeEntry:
    entry = session.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise LookupError(f"KB entry {entry_id} not found")
    return entry


def update_entry(session: Session, entry_id: int, actor: Actor, **fields: object) -> KnowledgeEntry:
    """Edit an entry. Changing content of a VERIFIED entry demotes it to DRAFT (needs re-verification)."""
    entry = get(session, entry_id)
    allowed = _CONTENT_FIELDS | {"key", "volatile", "valid_until", "source", "source_excerpt"}
    unknown = set(fields) - allowed
    if unknown:
        raise KBError(f"Unknown fields: {sorted(unknown)}")
    content_changed = False
    for name, value in fields.items():
        if name in ("title", "answer") and isinstance(value, str):
            value = _clean_text(value)
            if not value:
                raise KBError(f"{name} must not be empty")
            if detect_injection(value):
                raise KBError("Text looks like a prompt-injection instruction; refusing to store")
        if name == "category":
            value = KBCategory(str(value)).value
        if name in _CONTENT_FIELDS and getattr(entry, name) != value:
            content_changed = True
        setattr(entry, name, value)
    if content_changed:
        entry.version += 1
        if entry.status == KBStatus.VERIFIED.value:
            entry.status = KBStatus.DRAFT.value
            entry.verified_by = None
            entry.verified_at = None
    session.flush()
    _audit(session, actor, "kb.update", entry, fields=sorted(fields), status=entry.status)
    return entry


def verify(
    session: Session,
    entry_id: int,
    actor: Actor,
    *,
    valid_until: datetime | None = None,
    ttl_days: int | None = None,
) -> KnowledgeEntry:
    if not actor.is_human:
        raise HumanRequired("Only a human (supervisor/operator) can verify knowledge-base facts")
    entry = get(session, entry_id)
    if PLACEHOLDER_MARK in entry.answer:
        raise KBError("Entry still contains a TODO placeholder: fill in the real answer before verifying")
    if entry.status == KBStatus.DEPRECATED.value:
        raise KBError("Deprecated entry cannot be verified; create a new one")
    if valid_until is None and ttl_days is not None:
        valid_until = utcnow() + timedelta(days=ttl_days)
    if valid_until is None and entry.volatile and entry.valid_until is None:
        valid_until = utcnow() + timedelta(days=DEFAULT_VOLATILE_TTL_DAYS)
    if valid_until is not None:
        entry.valid_until = valid_until
    entry.status = KBStatus.VERIFIED.value
    entry.verified_by = actor.name
    entry.verified_at = utcnow()
    session.flush()
    _audit(session, actor, "kb.verify", entry, valid_until=entry.valid_until, version=entry.version)
    return entry


def deprecate(session: Session, entry_id: int, actor: Actor, reason: str = "") -> KnowledgeEntry:
    if not actor.is_human:
        raise HumanRequired("Only a human can deprecate knowledge-base facts")
    entry = get(session, entry_id)
    entry.status = KBStatus.DEPRECATED.value
    session.flush()
    _audit(session, actor, "kb.deprecate", entry, reason=reason)
    return entry


def is_usable(entry: KnowledgeEntry, now: datetime | None = None) -> bool:
    now = now or utcnow()
    if entry.status != KBStatus.VERIFIED.value:
        return False
    return entry.valid_until is None or entry.valid_until > now


def usable_entries(session: Session, categories: list[str] | None = None) -> list[KnowledgeEntry]:
    now = utcnow()
    q = select(KnowledgeEntry).where(
        KnowledgeEntry.status == KBStatus.VERIFIED.value,
        or_(KnowledgeEntry.valid_until.is_(None), KnowledgeEntry.valid_until > now),
    )
    if categories:
        q = q.where(KnowledgeEntry.category.in_(categories))
    return list(session.scalars(q))


def search(
    session: Session,
    query: str,
    *,
    language: str | None = None,
    limit: int = 3,
    min_score: float = 0.34,
    categories: list[str] | None = None,
    include_scripts: bool = False,
) -> list[Hit]:
    """Retrieve verified, non-expired facts relevant to `query`."""
    entries = [e for e in usable_entries(session, categories) if include_scripts or e.category != KBCategory.SCRIPTS.value]
    if not entries or not normalize(query):
        return []
    by_id = {e.id: e for e in entries}
    retriever = NgramRetriever([Doc(e.id, f"{e.title}\n{e.answer}", e.keywords) for e in entries])
    hits: list[Hit] = []
    for entry_id, score in retriever.search(query, limit=limit * 3):
        e = by_id[entry_id]
        adj = score * (1.0 if (language is None or e.language == language) else 0.9)
        if adj >= min_score:
            hits.append(Hit(e.id, e.category, e.language, e.title, e.answer, round(adj, 4), e.volatile))
    hits.sort(key=lambda h: -h.score)
    return hits[:limit]


def search_all(session: Session, query: str, *, limit: int = 10) -> list[KnowledgeEntry]:
    """Supervisor-facing search across ALL statuses (for the editor); never used to answer candidates."""
    rows = list(session.scalars(select(KnowledgeEntry).where(KnowledgeEntry.status != KBStatus.DEPRECATED.value)))
    if not rows or not normalize(query):
        return []
    by_id = {e.id: e for e in rows}
    r = NgramRetriever([Doc(e.id, f"{e.title}\n{e.answer}", e.keywords) for e in rows])
    return [by_id[i] for i, s in r.search(query, limit=limit) if s > 0.1]


def expiring(session: Session, within_days: int = 7) -> list[KnowledgeEntry]:
    horizon = utcnow() + timedelta(days=within_days)
    return list(
        session.scalars(
            select(KnowledgeEntry).where(
                KnowledgeEntry.status == KBStatus.VERIFIED.value,
                KnowledgeEntry.valid_until.is_not(None),
                KnowledgeEntry.valid_until <= horizon,
            )
        )
    )


def stats(session: Session) -> dict[str, int]:
    out = {s.value: 0 for s in KBStatus}
    for e in session.scalars(select(KnowledgeEntry)):
        out[e.status] = out.get(e.status, 0) + 1
    out["expired_or_expiring_7d"] = len(expiring(session, 7))
    return out


# ---- gap queue: questions we could not answer from verified KB ---------------------------------------------


def _qkey(question: str) -> str:
    return hashlib.sha1(normalize(question).encode("utf-8"), usedforsecurity=False).hexdigest()[:40]


def record_gap(session: Session, question: str, language: str | None = None) -> KnowledgeGap:
    clean = _clean_text(question)[:500]
    key = _qkey(clean)
    gap = session.scalar(select(KnowledgeGap).where(KnowledgeGap.question_key == key, KnowledgeGap.status == "OPEN"))
    if gap is None:
        gap = KnowledgeGap(question=clean, question_key=key, language=language, count=1)
        session.add(gap)
    else:
        gap.count += 1
    session.flush()
    return gap


def open_gaps(session: Session, limit: int = 100) -> list[KnowledgeGap]:
    return list(
        session.scalars(
            select(KnowledgeGap).where(KnowledgeGap.status == "OPEN").order_by(KnowledgeGap.count.desc()).limit(limit)
        )
    )


def resolve_gap(session: Session, gap_id: int, actor: Actor, entry_id: int | None = None) -> KnowledgeGap:
    if not actor.is_human:
        raise HumanRequired("Only a human can resolve a knowledge gap")
    gap = session.get(KnowledgeGap, gap_id)
    if gap is None:
        raise LookupError(f"Gap {gap_id} not found")
    gap.status = "RESOLVED"
    gap.resolved_entry_id = entry_id
    session.flush()
    return gap
