"""Repository-level security guarantees: no committed secrets, and *negative capabilities*.

The project brief forbids some things outright (financial Kaspi features, password/SMS-code storage, automated
candidate scoring, unofficial WhatsApp clients, messages outside the approval pipeline). These tests make sure nobody
can quietly add them later: they inspect the code/schema, not just behaviour.
"""

from __future__ import annotations

import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from recruiter.config import Settings
from recruiter.models import Base, Candidate

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
PKG = BACKEND / "recruiter"
TEXT_SUFFIXES = {".py", ".md", ".json", ".toml", ".yml", ".yaml", ".ts", ".tsx", ".css", ".html", ".txt", ".cfg", ".ini",
                 ".example", ".cjs", ".mjs", ".js", ".sh", ".ps1", ".bat", ""}
SKIP_DIRS = {"node_modules", ".venv", "dist", "__pycache__", ".git", ".pytest_cache", ".ruff_cache", "data"}


def _git(*args: str) -> list[str] | None:
    if shutil.which("git") is None or not (REPO / ".git").exists():
        return None
    out = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=False)
    return out.stdout.splitlines() if out.returncode == 0 else None


def _repo_files() -> list[Path]:
    """Tracked + untracked-but-not-ignored files (what *would* be committed); falls back to a directory walk."""
    listed = _git("ls-files", "-co", "--exclude-standard")
    if listed is not None:
        return [REPO / p for p in listed if (REPO / p).is_file()]
    return [p for p in REPO.rglob("*") if p.is_file() and not (set(p.relative_to(REPO).parts) & SKIP_DIRS)]


# ------------------------------------------------------------------------------------------------ secrets in repo
SECRET_PATTERNS = {
    "anthropic key": re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}"),
    "openrouter key": re.compile(r"sk-or-v1-[A-Za-z0-9]{20,}"),
    "openai-style key": re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}"),
    "aws access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "github token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    "slack token": re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),
    "meta/whatsapp access token": re.compile(r"\bEAA[A-Za-z0-9]{60,}"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}
# a quoted literal (code/config) or a bare `KEY=value` line (.env style); attribute access like `api_key=cfg.key` is not a secret
ASSIGNED_SECRET = re.compile(
    r"""(?i)(?:\b[A-Z0-9_]*(?:API_KEY|APP_SECRET|ACCESS_TOKEN|API_TOKEN|PASSWORD|SECRET)[A-Z0-9_]*\s*[:=]\s*["']([A-Za-z0-9_\-/+=.]{16,})["']"""
    r"""|^[A-Z0-9_]*(?:API_KEY|APP_SECRET|ACCESS_TOKEN|API_TOKEN|PASSWORD|SECRET)[A-Z0-9_]*=([A-Za-z0-9_\-/+=.]{16,})$)""", re.M)
PLACEHOLDER_HINTS = ("change", "your", "example", "placeholder", "xxxx", "<", "token-for-tests", "secret-for-tests", "test", "demo",
                     "dummy", "fake", "redacted", "***", "...", "generated", "random", "hunter")


def test_env_files_are_ignored_and_never_tracked():
    ignore = (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in ignore and "*.db" in ignore and "data/*" in ignore
    tracked = _git("ls-files")
    if tracked is None:
        pytest.skip("not a git checkout")
    offenders = [p for p in tracked if re.search(r"(^|/)\.env(\.|$)", p) and not p.endswith(".env.example")]
    assert offenders == []
    assert not [p for p in tracked if p.endswith((".db", ".db-wal", ".db-shm", ".sqlite"))]


def assigned_secrets(text: str) -> list[str]:
    found = []
    for m in ASSIGNED_SECRET.finditer(text):
        value = (m.group(1) or m.group(2))
        low = value.lower()
        if re.fullmatch(r"[a-z_]+(\.[a-z_]+)*", low):  # attribute chain such as cfg.anthropic_api_key
            continue
        if any(h in low for h in PLACEHOLDER_HINTS) or any(h in m.group(0).lower() for h in PLACEHOLDER_HINTS):
            continue
        found.append(m.group(0)[:40])
    return found


def test_no_real_looking_secrets_anywhere_in_the_repo():
    hits: list[str] = []
    for path in _repo_files():
        if path.suffix.lower() not in TEXT_SUFFIXES or path.stat().st_size > 2_000_000 or path.name == "package-lock.json":
            continue
        if path.name == "test_security_repo.py":
            continue  # this file plants fake secrets on purpose to prove the scanner works
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(REPO)
        hits += [f"{rel}: {kind}" for kind, rx in SECRET_PATTERNS.items() if rx.search(text)]
        hits += [f"{rel}: assigned secret-looking value -> {v}..." for v in assigned_secrets(text)]
    assert hits == [], "possible committed secrets:\n" + "\n".join(hits)


def test_scanner_itself_detects_a_planted_secret():
    """Guard against a scanner that silently matches nothing."""
    fake = "sk-ant-" + "A1b2C3d4" * 4
    assert SECRET_PATTERNS["anthropic key"].search(f"key = {fake}")
    assert assigned_secrets('WA_APP_SECRET="Zq9fK2mP7vX4tR8wL1nB6yH3"')
    assert assigned_secrets("OPENAI_API_KEY=Zq9fK2mP7vX4tR8wL1nB6yH3")
    assert not assigned_secrets("api_key=self.cfg.anthropic_api_key")
    assert not assigned_secrets("OPENAI_API_KEY=change-me-to-your-own-key")
    assert SECRET_PATTERNS["private key block"].search("-----BEGIN OPENSSH PRIVATE KEY-----")


# ------------------------------------------------------------------------------------------------ negative capabilities
FORBIDDEN_TOKENS = {"score", "scores", "rating", "rank", "ranking", "grade", "gender", "sex", "age", "birth", "birthday", "birthdate",
                    "dob", "nationality", "ethnicity", "ethnic", "race", "religion", "health", "disability", "disabled", "marital",
                    "pregnant", "pregnancy", "political", "orientation"}


def _protected(name: str) -> bool:
    """Match whole underscore/camel-separated words ("age", "birth_date"), never substrings ("language", "message")."""
    words = re.sub(r"([a-z])([A-Z])", r"\1_\2", name).lower().split("_")
    return bool(set(words) & FORBIDDEN_TOKENS)


def test_protected_attribute_matcher_is_word_based():
    assert _protected("age") and _protected("birth_date") and _protected("candidateScore") and _protected("risk_rank")
    assert not _protected("language") and not _protected("last_message_at") and not _protected("average_wait")


def test_no_automated_candidate_scoring_or_protected_attributes_in_the_schema():
    cols = [c.name for c in Candidate.__table__.columns]
    bad = [c for c in cols if _protected(c)]
    assert bad == [], f"candidate columns that look like scoring/protected data: {bad}"
    # the ONLY allowed numeric "score": similarity between two *records' names*, used to suggest duplicates for human review.
    allowed = {("duplicate_flags", "score")}
    for table in Base.metadata.tables.values():
        bad_cols = [c.name for c in table.columns if _protected(c.name) and (table.name, c.name) not in allowed]
        assert not bad_cols, (table.name, bad_cols)


def test_llm_extraction_schema_cannot_return_protected_attributes():
    from recruiter.agents import conversation

    schema = conversation.ANALYSIS_SCHEMA if hasattr(conversation, "ANALYSIS_SCHEMA") else None
    if schema is None:  # find the JSON-schema dict defined in the module
        schema = next(v for k, v in vars(conversation).items() if isinstance(v, dict) and "properties" in v)
    props = set(schema["properties"])
    assert not [p for p in props if _protected(p)], props


def test_kaspi_integration_has_no_financial_or_credential_capability():
    from recruiter.integrations import kaspi

    bad_word = re.compile(r"(pay|transfer|balance|money|card|bank|withdraw|deposit|invoice|sms|otp|password|passwd|login|pin\b|credential)", re.I)
    for name in ("MockKaspiAdapter", "ManualInboxAdapter"):
        cls = getattr(kaspi, name)
        public = [m for m in dir(cls) if not m.startswith("_")]
        assert not [m for m in public if bad_word.search(m)], (name, public)
    kaspi_fields = [f for f in Settings.model_fields if "kaspi" in f.lower()]
    assert not [f for f in kaspi_fields if bad_word.search(f)], kaspi_fields
    assert kaspi_fields, "expected at least kaspi_adapter"


def test_no_password_or_sms_code_fields_exist_anywhere_in_the_schema_or_settings():
    bad = re.compile(r"(password|passwd|sms|otp|pin_code|cvv|card_number|iban)", re.I)
    cols = [f"{t.name}.{c.name}" for t in Base.metadata.tables.values() for c in t.columns if bad.search(c.name)]
    assert cols == []
    assert not [f for f in Settings.model_fields if re.search(r"(sms|otp|kaspi.*(pass|login|pin))", f, re.I)]


def _python_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if "__pycache__" not in p.parts]


def test_no_ui_automation_or_unofficial_whatsapp_clients_in_the_code_or_dependencies():
    """Decided in docs/RESEARCH.md: no Android UI automation of a banking app, no reverse-engineered WhatsApp clients."""
    banned_imports = {"appium", "uiautomator2", "adbutils", "pure_python_adb", "selenium", "playwright", "pyppeteer", "pywhatkit",
                      "yowsup", "whatsapp_web", "pyautogui", "pywinauto"}
    for path in _python_files(PKG):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.split(".")[0]]
            assert not (set(names) & banned_imports), (path, names)
    manifests = (BACKEND / "pyproject.toml").read_text(encoding="utf-8").lower()
    pkg_json = (REPO / "frontend" / "package.json")
    if pkg_json.exists():
        manifests += pkg_json.read_text(encoding="utf-8").lower()
    for banned in ("baileys", "whatsapp-web.js", "venom-bot", "yowsup", "appium", "uiautomator", "pywhatkit"):
        assert banned not in manifests, banned


def test_whatsapp_sending_has_a_single_choke_point():
    """Every WhatsApp send must go through services/delivery.py (policy, allowlist, dry-run, approval, idempotency)."""
    allowed = {PKG / "services" / "delivery.py", PKG / "integrations" / "whatsapp.py"}
    senders = {"send_text", "send_report", "send_template_report"}
    offenders: list[str] = []
    for path in _python_files(PKG):
        if path in allowed:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in senders:
                offenders.append(f"{path.relative_to(BACKEND)}:{node.lineno}")
    assert offenders == [], f"WhatsApp is sent to outside services/delivery.py: {offenders}"


def test_llm_layer_never_gives_the_model_tools_or_actions():
    """The model only proposes text/JSON. If someone adds `tools=` the injection blast-radius changes — fail loudly."""
    for path in _python_files(PKG / "llm"):
        src = path.read_text(encoding="utf-8")
        assert not re.search(r"""["']tools["']\s*:|\btools\s*=|["']tool_choice["']|\bfunctions\s*=""", src), path


def test_mcp_server_exposes_no_approval_or_configuration_capability():
    """The assistant connected through MCP must stay unable to approve/verify/arm (also covered in test_mcp, kept as a repo guard)."""
    src = (PKG / "mcp_server" / "server.py").read_text(encoding="utf-8")
    for forbidden in ("approve_outbox", "verify_kb", "confirm_registration", "set_mode", "arm_live", "emergency_clear", "merge_candidates"):
        assert forbidden not in src, forbidden


def test_candidate_text_is_never_logged_by_our_code():
    """`log.*(...)` calls must not interpolate message bodies (candidate text may hold personal data or secrets)."""
    offenders: list[str] = []
    for path in _python_files(PKG):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"debug", "info", "warning", "error", "exception"}
                    and isinstance(node.func.value, ast.Name) and node.func.value.id in {"log", "logger"}):
                text = ast.unparse(node)
                if re.search(r"\.(body|text)\b|\bbody\b|\bmessage_text\b", text) and "len(" not in text:
                    offenders.append(f"{path.relative_to(BACKEND)}:{node.lineno}: {text[:80]}")
    assert offenders == [], offenders
