"""Packaging / deployment files: .env.example, Docker, compose and MCP client configs must be safe and truthful."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path

import pytest
import yaml
from mcp import Client, StdioServerParameters

from recruiter import config as config_mod
from recruiter.config import Settings

ROOT = Path(__file__).resolve().parents[2]
SECRETISH = re.compile(r"(token|key|secret|password)", re.I)


def _env_pairs(path: Path) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        assert sep, f"not KEY=VALUE: {line!r}"
        assert key not in pairs, f"duplicate key {key}"
        pairs[key.strip()] = value.strip()
    return pairs


# ------------------------------------------------------------------------------------------ .env.example
def test_env_example_documents_every_setting_and_only_those():
    pairs = _env_pairs(ROOT / ".env.example")
    fields = {name.upper() for name in Settings.model_fields}
    assert fields - set(pairs) == set(), "settings missing from .env.example"
    assert set(pairs) - fields == set(), "unknown keys in .env.example"


def test_env_example_has_no_secrets_and_matches_defaults(tmp_path):
    pairs = _env_pairs(ROOT / ".env.example")
    for key, value in pairs.items():
        if SECRETISH.search(key):
            assert value == "", f"{key} must be empty in the example (never ship a real secret)"
    loaded = Settings(_env_file=ROOT / ".env.example")
    default = Settings(_env_file=None)
    assert loaded.model_dump() == default.model_dump(), "documented defaults drifted from the code"
    # the safe posture is the default
    assert loaded.allow_live_sending is False and loaded.allow_insecure_no_auth is False
    assert loaded.whatsapp_provider == "mock" and loaded.default_mode == "MANUAL"
    assert loaded.llm_send_pii_to_external is False and loaded.api_host == "127.0.0.1"


def test_recruiter_env_file_is_honoured_from_any_working_directory(tmp_path, monkeypatch):
    env = tmp_path / "private.env"
    env.write_text("API_TOKEN=unit-test-token\nDEFAULT_MODE=SEMI_AUTO\nSUPERVISOR_PHONES=+77000000001\n", encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("RECRUITER_ENV_FILE", str(env))
    config_mod.get_settings.cache_clear()
    try:
        cfg = config_mod.get_settings()
        assert cfg.api_token == "unit-test-token" and cfg.default_mode == "SEMI_AUTO"
        assert cfg.supervisor_phone_list == ["+77000000001"]
    finally:
        config_mod.get_settings.cache_clear()


# ------------------------------------------------------------------------------------------ Docker / compose
def test_compose_is_loopback_only_and_keeps_secrets_out():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert {"api", "worker"} <= set(services)
    for name, svc in services.items():
        for port in svc.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port} beyond loopback"
        env = svc.get("environment", {})
        for key, value in (env.items() if isinstance(env, dict) else []):
            assert not (SECRETISH.search(key) and value), f"secret-like {key} hard-coded in compose"
    # the private .env is passed at runtime, never baked in; its absence must not break `compose config`
    api_env_file = services["api"]["env_file"]
    assert api_env_file == [{"path": ".env", "required": False}]
    assert services["api"]["cap_drop"] == ["ALL"] and "no-new-privileges:true" in services["api"]["security_opt"]
    # data (personal data!) lives in a named volume
    assert "recruiter-data:/data" in services["api"]["volumes"] and "recruiter-data" in compose["volumes"]
    # tables are created by the api before the worker starts (no start-up race)
    assert services["worker"]["depends_on"]["api"]["condition"] == "service_healthy"
    # the optional local-LLM container is opt-in only
    assert services["ollama"]["profiles"] == ["ollama"] and "ports" not in services["ollama"]


def test_dockerfile_and_dockerignore_keep_secrets_and_personal_data_out_of_the_image():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert not re.search(r"^\s*(COPY|ADD)\b.*\.env", dockerfile, re.M)
    assert not re.search(r"^\s*(ENV|ARG)\s+\w*(TOKEN|KEY|SECRET|PASSWORD)\w*\s*=?\s*\S", dockerfile, re.M | re.I)
    assert re.search(r"^USER\s+app", dockerfile, re.M), "must not run as root"
    assert "--i-know-it-is-exposed" in dockerfile and "0.0.0.0" in dockerfile  # only valid because compose binds 127.0.0.1
    ignore = {ln.strip() for ln in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()}
    for must in (".env", ".env.*", "data", ".git", "**/*.db", "**/*.sqlite"):
        assert must in ignore, f".dockerignore must exclude {must}"


# ------------------------------------------------------------------------------------------ MCP client configs
@pytest.mark.parametrize("name", ["claude_desktop_config.example.json", "claude_desktop_config.linux-mac.example.json"])
def test_claude_desktop_examples_carry_no_secrets(name):
    cfg = json.loads((ROOT / "deploy" / name).read_text(encoding="utf-8"))
    server = cfg["mcpServers"]["courier-recruiting-agent"]
    assert re.search(r"recruiter-mcp(\.exe)?$", server["command"])
    # only a POINTER to the private .env; keys never live in the client config
    assert set(server["env"]) == {"RECRUITER_ENV_FILE"}


# ------------------------------------------------------------------------------------------ real stdio MCP process
def test_mcp_server_speaks_stdio_with_shared_env_file_from_another_cwd(tmp_path):
    """Spawn the real server process the way Claude Desktop does: other cwd, config only via RECRUITER_ENV_FILE."""
    data = tmp_path / "data"
    env_file = tmp_path / "shared.env"
    env_file.write_text(
        f"DATABASE_URL=sqlite:///{data}/recruiter.db\nDATA_DIR={data}\nBACKUP_DIR={data}/backups\n"
        "WHATSAPP_PROVIDER=mock\nKASPI_ADAPTER=mock\n",
        encoding="utf-8",
    )
    elsewhere = tmp_path / "cwd"
    elsewhere.mkdir()
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "recruiter.mcp_server.server"], cwd=str(elsewhere),
        env={"RECRUITER_ENV_FILE": str(env_file)},
    )

    async def go():
        async with Client(params) as c:
            tools = {t.name for t in (await c.list_tools()).tools}
            health = await c.call_tool("check_system_health", {})
            stats = await c.call_tool("get_daily_statistics", {})
            return tools, health, stats

    tools, health, stats = asyncio.run(asyncio.wait_for(go(), timeout=60))
    assert len(tools) == 14 and "send_approved_whatsapp_report" in tools
    assert not health.is_error and not stats.is_error
    assert (data / "recruiter.db").exists(), "the server must use the DB named in the shared env file"
