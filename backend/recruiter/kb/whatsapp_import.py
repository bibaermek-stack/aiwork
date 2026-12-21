"""WhatsApp chat-export parser + importer that produces *DRAFT* knowledge-base entries.

Supported formats (the "Export chat → without media" .txt, also a .zip containing it):
  Android:  `12/03/2024, 14:05 - Name: text`   `12.03.2024, 2:05 PM - Name: text`
  iOS:      `[12.03.2024, 14:05:33] Name: text`
Multi-line messages, system lines, "media omitted" placeholders and invisible LRM marks are handled.

What the importer does — and does NOT do
----------------------------------------
* It never marks anything VERIFIED. Every candidate entry is a DRAFT for the supervisor to review.
* Phone numbers / e-mails are masked, secrets (codes, cards, passwords) are redacted, and lines that look like
  instructions aimed at an AI (prompt injection) are skipped and counted, never stored.
* Authors are not stored; only the text and a short masked excerpt of context.
* Entries with money/percent/time figures are flagged `volatile` so they expire after verification.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..actors import Actor
from ..enums import KBCategory
from ..models import KnowledgeEntry
from ..safety import detect_injection, redact_pii_for_external, redact_secrets
from . import service as kb

_LRM = "\u200e\u200f\u202a\u202b\u202c"
_DATE = r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}"
_TIME = r"\d{1,2}:\d{2}(?::\d{2})?(?:\s?[APap]\.?[Mm]\.?)?"
_ANDROID = re.compile(rf"^(?P<d>{_DATE}),?\s+(?P<t>{_TIME})\s+[-–—]\s+(?P<rest>.*)$")
_IOS = re.compile(rf"^\[(?P<d>{_DATE}),?\s+(?P<t>{_TIME})\]\s+(?P<rest>.*)$")
_MEDIA = re.compile(
    r"(?i)^(<media omitted>|<медиафайлы не включены>|<медиа не включены>|"
    r"(image|video|audio|sticker|gif|document)\s+omitted|файл не включен|<this message was edited>)$"
)

_VOLATILE = re.compile(r"(?i)(₸|\btг\b|тенге|теңге|\d\s?%|руб|kzt|в\s+(час|день|неделю|месяц)|\d{1,2}[:.]\d{2}|за\s+заказ|бонус)")

_CATEGORY_RULES: list[tuple[KBCategory, re.Pattern[str]]] = [
    (KBCategory.PAYMENT, re.compile(r"(?i)(оплат|выплат|заработ|доход|ставк|тариф|залог|депозит|төлем|табыс|ақша)")),
    (KBCategory.THERMOBAG, re.compile(r"(?i)(термосум|термо-сум|сумк|термосөмке|сөмке)")),
    (KBCategory.REGISTRATION, re.compile(r"(?i)(регистрац|зарегистр|анкет|ссылк|документ|тіркел|құжат|сілтеме)")),
    (KBCategory.SCHEDULE, re.compile(r"(?i)(график|смен[аыу]|выходн|час[ао]в работы|кестe|кесте|ауысым)")),
    (KBCategory.VEHICLES, re.compile(r"(?i)(велосипед|самокат|мопед|автомобил|машин|пешк|права|көлік|жаяу)")),
    (KBCategory.OFFICE, re.compile(r"(?i)(офис|адрес|находимся|приезжайте|кеңсе|мекенжай)")),
    (KBCategory.REPORTING, re.compile(r"(?i)(отчет|отчёт|супервайзер|куратор|есеп)")),
    (KBCategory.DUTIES, re.compile(r"(?i)(обязан|доставк|заказ|клиент|міндет|тапсырыс)")),
    (KBCategory.WORKING_CONDITIONS, re.compile(r"(?i)(услови|подработк|вакансия|курьер|жағдай|шарт)")),
]


@dataclass
class ChatMessage:
    ts: datetime | None
    author: str
    text: str


@dataclass
class ImportReport:
    messages: int = 0
    authors: dict[str, int] = field(default_factory=dict)
    candidates: int = 0
    created: int = 0
    skipped_duplicate: int = 0
    skipped_injection: int = 0
    skipped_short: int = 0
    secrets_redacted: int = 0
    entry_ids: list[int] = field(default_factory=list)


# ------------------------------------------------------------------------------------------- parsing


def read_export(path: Path) -> str:
    """Read an exported chat (.txt or a .zip that contains one .txt)."""
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".txt")]
            if not names:
                raise ValueError("No .txt file found inside the zip")
            return zf.read(names[0]).decode("utf-8-sig", errors="replace")
    return path.read_text(encoding="utf-8-sig", errors="replace")


def _split_date(d: str) -> list[int]:
    return [int(x) for x in re.split(r"[./-]", d)]


def _detect_dmy(dates: list[str]) -> bool:
    """True = day first (default for KZ/RU). Switch to month-first only if the data proves it."""
    first_gt12 = second_gt12 = False
    for d in dates:
        a, b, _ = _split_date(d)
        first_gt12 |= a > 12
        second_gt12 |= b > 12
    return not (second_gt12 and not first_gt12)


def _parse_ts(d: str, t: str, dmy: bool) -> datetime | None:
    a, b, y = _split_date(d)
    if a > 31 and y <= 31:  # YYYY-MM-DD style
        y, a, b = a, b, y
        day, month = b, a
    else:
        day, month = (a, b) if dmy else (b, a)
    year = y + 2000 if y < 100 else y
    t = t.replace("\u202f", " ").strip()
    pm = re.search(r"(?i)\bp\.?m\.?$", t)
    am = re.search(r"(?i)\ba\.?m\.?$", t)
    t_clean = re.sub(r"(?i)\s?[ap]\.?m\.?$", "", t)
    parts = [int(x) for x in t_clean.split(":")]
    hour, minute = parts[0], parts[1]
    second = parts[2] if len(parts) > 2 else 0
    if pm and hour < 12:
        hour += 12
    if am and hour == 12:
        hour = 0
    try:
        return datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def parse_export(text: str) -> list[ChatMessage]:
    text = text.replace("\u202f", " ").translate({ord(c): None for c in _LRM})
    lines = [ln.rstrip("\r") for ln in text.replace("\r\n", "\n").split("\n")]
    raw: list[tuple[str, str, str]] = []  # (date, time, rest)
    cur: list[str] | None = None
    items: list[list[str]] = []
    for ln in lines:
        m = _ANDROID.match(ln) or _IOS.match(ln)
        if m:
            cur = [m.group("d"), m.group("t"), m.group("rest")]
            items.append(cur)
        elif cur is not None:
            cur[2] += "\n" + ln
    raw = [(i[0], i[1], i[2]) for i in items]
    dmy = _detect_dmy([r[0] for r in raw])
    out: list[ChatMessage] = []
    for d, t, rest in raw:
        author, sep, body = rest.partition(": ")
        if not sep or len(author) > 60 or "\n" in author:
            continue  # system message ("Messages are end-to-end encrypted", "X added Y", ...)
        body = body.strip()
        if not body or _MEDIA.match(body.strip().lower()):
            continue
        out.append(ChatMessage(_parse_ts(d, t, dmy), author.strip(), body))
    return out


# ------------------------------------------------------------------------------------------- importing


def _mask(text: str) -> str:
    clean, _ = redact_secrets(text, strict=False)
    return redact_pii_for_external(clean).strip()


def _classify(text: str) -> KBCategory:
    for cat, rx in _CATEGORY_RULES:
        if rx.search(text):
            return cat
    return KBCategory.FAQ


def _fingerprint(text: str) -> str:
    norm = re.sub(r"\W+", " ", text.casefold()).strip()
    return hashlib.sha1(norm.encode("utf-8"), usedforsecurity=False).hexdigest()[:20]


def extract_candidates(
    messages: list[ChatMessage], staff: set[str] | None = None, min_chars: int = 60, qa_window: int = 4
) -> list[tuple[str, str, str]]:
    """Return (title, answer, excerpt) triples.

    * If `staff` authors are given: Q/A pairs (a question followed by a staff reply) and long staff messages.
    * Without `staff`: only long messages (the operator should pass --staff to get better quality).
    """
    staff_l = {s.casefold() for s in staff} if staff else None
    out: list[tuple[str, str, str]] = []
    used: set[int] = set()

    def is_staff(m: ChatMessage) -> bool:
        return staff_l is None or m.author.casefold() in staff_l

    for i, m in enumerate(messages):
        if staff_l is not None and not is_staff(m) and "?" in m.text:
            for j in range(i + 1, min(i + 1 + qa_window, len(messages))):
                r = messages[j]
                if is_staff(r) and j not in used and len(r.text) >= 15:
                    used.add(j)
                    excerpt = f"Q: {m.text}\nA: {r.text}"
                    out.append((m.text.strip().splitlines()[0][:300], r.text.strip(), excerpt))
                    break
    for i, m in enumerate(messages):
        if i in used or not is_staff(m) or len(m.text) < min_chars:
            continue
        first = m.text.strip().splitlines()[0]
        out.append((first[:120] + ("…" if len(first) > 120 else ""), m.text.strip(), m.text.strip()))
    return out


def import_export(
    session: Session,
    actor: Actor,
    text: str,
    *,
    source_name: str,
    staff: set[str] | None = None,
    min_chars: int = 60,
    dry_run: bool = False,
) -> ImportReport:
    msgs = parse_export(text)
    report = ImportReport(messages=len(msgs), authors=dict(Counter(m.author for m in msgs)))
    existing = {_fingerprint(a) for a in session.scalars(select(KnowledgeEntry.answer))}
    for title, answer, excerpt in extract_candidates(msgs, staff, min_chars):
        report.candidates += 1
        if detect_injection(answer) or detect_injection(title):
            report.skipped_injection += 1
            continue
        _, flags_a = redact_secrets(answer, strict=False)
        if flags_a:
            report.secrets_redacted += 1
        title_m, answer_m, excerpt_m = _mask(title), _mask(answer), _mask(excerpt)
        if len(answer_m) < 15:
            report.skipped_short += 1
            continue
        fp = _fingerprint(answer_m)
        if fp in existing:
            report.skipped_duplicate += 1
            continue
        existing.add(fp)
        if dry_run:
            report.created += 1
            continue
        entry = kb.create_entry(
            session,
            actor,
            category=_classify(answer_m + " " + title_m),
            title=title_m,
            answer=answer_m,
            language="kk" if _looks_kk(answer_m) else "ru",
            volatile=bool(_VOLATILE.search(answer_m)),
            source=f"whatsapp-export:{source_name}",
            source_excerpt=excerpt_m[:2000],
        )
        report.created += 1
        report.entry_ids.append(entry.id)
    return report


def _looks_kk(text: str) -> bool:
    return len(re.findall("[әғқңөұүһіӘҒҚҢӨҰҮҺІ]", text)) >= 2
