"""Operator command line: `recruiter <command>`.

Every command here is run by a person on their own machine, so it acts as the human operator `cli`
(human-only gates such as adding a report recipient are therefore allowed). Nothing here sends a
message to anybody: sending is done by the worker, only for approved outbox rows, and only in live mode.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from . import __version__
from .actors import operator
from .config import get_settings
from .enums import CandidateStatus
from .logging_setup import configure_logging
from .models import Candidate, Supervisor, utcnow

CLI_ACTOR = operator("cli")

# Candidates in these states are finished; only they can be anonymised by the retention command.
_RETENTION_STATUSES = {CandidateStatus.CLOSED.value, CandidateStatus.SUPERVISOR_NOTIFIED.value}


_OPENED: list = []  # apps built by this invocation, released in main()


def _app():
    from .app import build_app

    cfg = get_settings()
    configure_logging(cfg.log_level, cfg.data_dir / "logs")
    app = build_app(cfg)
    _OPENED.append(app)
    return app


def _print(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


# ------------------------------------------------------------------------------------------ commands


def cmd_version(_: argparse.Namespace) -> int:
    print(__version__)
    return 0


def cmd_init_db(_: argparse.Namespace) -> int:
    app = _app()
    print(f"Database ready: {app.db.url.split('///')[-1] if app.db.is_sqlite else 'postgres'}")
    return 0


def cmd_gen_token(_: argparse.Namespace) -> int:
    """Print a random API token. It is NOT written anywhere: paste it into your private .env as API_TOKEN=..."""
    print(secrets.token_urlsafe(32))
    return 0


def cmd_kb_seed(_: argparse.Namespace) -> int:
    from .kb.seed import seed_checklist

    app = _app()
    with app.db.session() as s:
        n = seed_checklist(s, CLI_ACTOR)
    print(f"{n} placeholder entries created. They contain NO facts: a supervisor must fill and verify each one.")
    return 0


def cmd_kb_import(args: argparse.Namespace) -> int:
    from .kb import whatsapp_import

    path = Path(args.file)
    if not path.is_file():
        print(f"File not found: {path}", file=sys.stderr)
        return 2
    staff = {x.strip() for x in (args.staff or "").split(",") if x.strip()} or None
    app = _app()
    text = whatsapp_import.read_export(path)
    with app.db.session() as s:
        rep = whatsapp_import.import_export(
            s, CLI_ACTOR, text, source_name=path.name, staff=staff, min_chars=args.min_chars, dry_run=not args.apply
        )
    _print({k: v for k, v in rep.__dict__.items() if k != "entry_ids"} | {"entries_created": len(rep.entry_ids)})
    if args.apply:
        print("Entries are DRAFTS (not verified): the bot will not use them until a supervisor verifies each one.")
    else:
        print("Dry run: nothing was stored. Re-run with --apply to create DRAFT entries.")
    return 0


def cmd_backup(_: argparse.Namespace) -> int:
    from .services import health

    app = _app()
    print(health.make_backup(app))
    return 0


def cmd_health(_: argparse.Namespace) -> int:
    from .services import health

    app = _app()
    rep = health.check_system_health(app)
    _print(rep)
    return 0 if rep.get("status") in ("ok", "degraded") else 1


def cmd_supervisors(args: argparse.Namespace) -> int:
    from .services import supervisors as sup

    app = _app()
    with app.db.session() as s:
        if args.action == "add":
            if not (args.name and args.phone):
                print("usage: recruiter supervisors add --name NAME --phone +7701... [--city CITY]", file=sys.stderr)
                return 2
            row = sup.add_supervisor(s, CLI_ACTOR, args.name, args.phone, args.city)
            print(f"Supervisor #{row.id} saved (reports go only to allow-listed numbers).")
        elif args.action == "remove":
            if args.id is None:
                print("usage: recruiter supervisors remove --id N", file=sys.stderr)
                return 2
            sup.deactivate_supervisor(s, CLI_ACTOR, args.id)
            print(f"Supervisor #{args.id} deactivated.")
        else:
            for r in s.scalars(select(Supervisor).order_by(Supervisor.id)):
                phone = r.phone_e164
                masked = f"{phone[:4]}***{phone[-2:]}" if phone and len(phone) > 6 else "***"
                print(f"#{r.id}  {r.name}  {masked}  city={r.city or '*'}  {'active' if r.active else 'inactive'}")
    return 0


def cmd_purge_pii(args: argparse.Namespace) -> int:
    """Anonymise finished candidates (CLOSED / SUPERVISOR_NOTIFIED) with no activity for N days.

    Dry-run unless --yes is passed. Names, phones, message and outbox texts are removed;
    aggregate counters stay so statistics remain correct.
    """
    from .services import candidates as cand_svc

    if args.days < 1:
        print("--days must be at least 1", file=sys.stderr)
        return 2
    app = _app()
    cutoff = utcnow() - timedelta(days=args.days)
    with app.db.session() as s:
        rows = list(
            s.scalars(
                select(Candidate).where(
                    Candidate.anonymized.is_(False),
                    Candidate.status.in_(_RETENTION_STATUSES),
                    Candidate.updated_at < cutoff,
                )
            )
        )
        ids = [c.candidate_id for c in rows]
        if args.yes:
            for c in rows:
                cand_svc.anonymize(s, c, CLI_ACTOR, reason=f"retention>{args.days}d")
    verb = "anonymised" if args.yes else "would be anonymised (dry run, add --yes)"
    print(f"{len(ids)} candidate(s) {verb}.")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    cfg = get_settings()
    if not cfg.api_token and not cfg.allow_insecure_no_auth:
        print("API_TOKEN is empty. Generate one with `recruiter gen-token` and put it into your private .env file.", file=sys.stderr)
        return 2
    host = args.host or cfg.api_host
    if host not in ("127.0.0.1", "localhost", "::1") and not args.i_know_it_is_exposed:
        print(
            f"Refusing to bind {host}: the API holds personal data. Keep 127.0.0.1 and put a TLS reverse proxy in front, "
            "or pass --i-know-it-is-exposed.",
            file=sys.stderr,
        )
        return 2
    uvicorn.run("recruiter.api:app_factory", factory=True, host=host, port=args.port or cfg.api_port, log_level="info")
    return 0


def cmd_worker(_: argparse.Namespace) -> int:
    from .worker.runner import main as worker_main

    worker_main()
    return 0


# ------------------------------------------------------------------------------------------ parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="recruiter", description="Courier recruiting agent — operator tools")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("version", help="print the version").set_defaults(func=cmd_version)
    sub.add_parser("init-db", help="create the database tables").set_defaults(func=cmd_init_db)
    sub.add_parser("gen-token", help="print a random API token (not stored anywhere)").set_defaults(func=cmd_gen_token)
    sub.add_parser("kb-seed", help="create empty knowledge-base placeholders for the supervisor to fill").set_defaults(func=cmd_kb_seed)

    k = sub.add_parser("kb-import", help="import a WhatsApp chat export as DRAFT knowledge entries")
    k.add_argument("file")
    k.add_argument("--staff", default="", help="comma-separated author names that are staff/supervisors (their answers are used)")
    k.add_argument("--min-chars", type=int, default=60)
    k.add_argument("--apply", action="store_true", help="store the entries (default: dry run)")
    k.set_defaults(func=cmd_kb_import)

    sub.add_parser("backup", help="make a consistent database backup now").set_defaults(func=cmd_backup)
    sub.add_parser("health", help="print the system health report (exit 1 when down)").set_defaults(func=cmd_health)

    s = sub.add_parser("supervisors", help="manage the allow-list of report recipients")
    s.add_argument("action", choices=["list", "add", "remove"])
    s.add_argument("--name")
    s.add_argument("--phone")
    s.add_argument("--city")
    s.add_argument("--id", type=int)
    s.set_defaults(func=cmd_supervisors)

    pp = sub.add_parser("purge-pii", help="anonymise finished candidates after N idle days (dry run unless --yes)")
    pp.add_argument("--days", type=int, required=True)
    pp.add_argument("--yes", action="store_true")
    pp.set_defaults(func=cmd_purge_pii)

    sv = sub.add_parser("serve", help="run the HTTP API + dashboard")
    sv.add_argument("--host")
    sv.add_argument("--port", type=int)
    sv.add_argument("--i-know-it-is-exposed", action="store_true")
    sv.set_defaults(func=cmd_serve)

    sub.add_parser("worker", help="run the background worker").set_defaults(func=cmd_worker)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    opened_before = len(_OPENED)
    try:
        return int(args.func(args) or 0)
    except (ValueError, LookupError, PermissionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        while len(_OPENED) > opened_before:  # only what THIS call opened (a caller may hold apps of its own)
            _OPENED.pop().db.dispose()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
