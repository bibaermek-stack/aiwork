"""Kaspi Работа adapters.

There is NO public Kaspi Работа API (see docs/RESEARCH.md). Therefore:

* `manual` — the operator brings messages in: drop a JSON file into `data/inbox/` or paste via the dashboard /
  `POST /api/inbox`. Replies are drafted by the AI and the operator copies them into the Kaspi chat by hand
  (outbox state MANUAL_REQUIRED), then clicks "sent".
* `mock`   — in-memory synthetic candidates for demos and tests. Nothing external is touched.

Driving the Kaspi Android app by UI automation is deliberately NOT implemented: it is a banking app, automation
risks the account, breaks on every UI change, and is not an agreed integration.

Inbox JSON (file may hold one object or a list):
  {"external_id": "k-1001", "kaspi_candidate_id": "K123", "name": "Айдос", "phone": "+7701…", "city": "Астана",
   "text": "Здравствуйте, ещё актуально?", "ts": "2026-12-20T10:00:00+05:00"}
"""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .base import InboundEvent

log = logging.getLogger("recruiter.kaspi")


def event_from_dict(d: dict[str, Any]) -> InboundEvent:
    text = str(d.get("text") or d.get("message") or "").strip()
    if not text and not d.get("name"):
        raise ValueError("inbox item needs at least 'text' or 'name'")
    ts = None
    if d.get("ts"):
        try:
            ts = datetime.fromisoformat(str(d["ts"]))
        except ValueError:
            ts = None
    ext = str(d.get("external_id") or "").strip() or f"manual-{uuid.uuid4().hex[:12]}"
    return InboundEvent(
        external_id=ext,
        text=text or "(новая заявка)",
        kaspi_candidate_id=(str(d["kaspi_candidate_id"]).strip() if d.get("kaspi_candidate_id") else None),
        name=(str(d["name"]).strip() if d.get("name") else None),
        phone=(str(d["phone"]).strip() if d.get("phone") else None),
        city=(str(d["city"]).strip() if d.get("city") else None),
        ts=ts,
    )


class ManualInboxAdapter:
    name = "manual"
    supports_send = False

    def __init__(self, inbox_dir: Path):
        self.dir = inbox_dir
        self.processed = inbox_dir / "processed"
        self.rejected = inbox_dir / "rejected"
        self._pending_files: dict[str, Path] = {}
        self.last_error: str | None = None

    def poll(self) -> list[InboundEvent]:
        self.dir.mkdir(parents=True, exist_ok=True)
        events: list[InboundEvent] = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                items = raw if isinstance(raw, list) else [raw]
                parsed = [event_from_dict(i) for i in items]
            except (OSError, ValueError, TypeError) as exc:
                self.last_error = f"{path.name}: {exc}"
                log.warning("Bad inbox file %s: %s", path.name, exc)
                self.rejected.mkdir(exist_ok=True)
                shutil.move(str(path), str(self.rejected / path.name))
                continue
            for ev in parsed:
                self._pending_files[ev.external_id] = path
            events.extend(parsed)
        return events

    def ack(self, events: list[InboundEvent]) -> None:
        """Called after the events were durably stored in the DB; only now are the files moved away."""
        files = {self._pending_files.pop(e.external_id) for e in events if e.external_id in self._pending_files}
        self.processed.mkdir(exist_ok=True)
        for path in files:
            still_needed = any(p == path for p in self._pending_files.values())
            if path.exists() and not still_needed:
                target = self.processed / f"{datetime.now():%Y%m%d-%H%M%S}-{path.name}"
                shutil.move(str(path), str(target))

    def health(self) -> dict[str, object]:
        return {
            "adapter": self.name,
            "mode": "manual: operator imports messages and copies replies by hand",
            "inbox_dir": str(self.dir),
            "waiting_files": len(list(self.dir.glob("*.json"))) if self.dir.exists() else 0,
            "last_error": self.last_error,
            "official_api": False,
        }


class MockKaspiAdapter:
    name = "mock"
    supports_send = False

    def __init__(self) -> None:
        self._queue: list[InboundEvent] = []

    def push(self, **kw: Any) -> InboundEvent:
        ev = event_from_dict(kw)
        self._queue.append(ev)
        return ev

    def poll(self) -> list[InboundEvent]:
        return list(self._queue)

    def ack(self, events: list[InboundEvent]) -> None:
        ids = {e.external_id for e in events}
        self._queue = [e for e in self._queue if e.external_id not in ids]

    def health(self) -> dict[str, object]:
        return {"adapter": self.name, "mode": "synthetic data only", "queued": len(self._queue), "official_api": False}
