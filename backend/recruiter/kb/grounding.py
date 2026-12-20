"""Grounding check: every figure in an outgoing factual reply must come from verified KB text.

This is the guard against the model inventing prices, hours or percentages. Anything it cannot ground is
flagged UNVERIFIED_NUMBER and can never be auto-sent.
"""

from __future__ import annotations

import re

_LIST_MARKER = re.compile(r"(?m)^\s*\d{1,2}\s*[.)]\s+")
_TIME = re.compile(r"\b\d{1,2}[:.]\d{2}\b")
_NUMBER = re.compile(r"\d+(?:[ \u00a0]\d{3})*(?:[.,]\d+)?")


def _canon(num: str) -> str:
    n = num.replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if "." in n:
        n = n.rstrip("0").rstrip(".")
    return n.lstrip("0") or "0"


def numbers_in(text: str) -> set[str]:
    t = _LIST_MARKER.sub("", text)
    out: set[str] = set()
    for m in _TIME.finditer(t):
        out.add(m.group(0).replace(".", ":"))
    t_no_time = _TIME.sub(" ", t)
    for m in _NUMBER.finditer(t_no_time):
        out.add(_canon(m.group(0)))
    return out


def ungrounded_numbers(reply: str, *allowed_texts: str) -> list[str]:
    """Numbers present in `reply` but absent from every allowed text (KB passages, the candidate's own message...)."""
    allowed: set[str] = set()
    for t in allowed_texts:
        allowed |= numbers_in(t)
    return sorted(n for n in numbers_in(reply) if n not in allowed)
