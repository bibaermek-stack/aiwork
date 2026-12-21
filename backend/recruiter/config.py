"""Runtime configuration. Secrets come from the environment / .env only (never from code)."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ---- storage ----
    database_url: str = "sqlite:///./data/recruiter.db"
    data_dir: Path = Path("./data")
    backup_dir: Path = Path("./data/backups")
    backup_keep: int = 14
    backup_interval_hours: float = 6.0

    # ---- API / dashboard ----
    max_request_bytes: int = 1_000_000  # request-body cap (the WhatsApp-export upload has its own, larger cap)
    api_token: str = ""  # REQUIRED for the HTTP API unless allow_insecure_no_auth=true (dev only)
    allow_insecure_no_auth: bool = False
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: str = "http://127.0.0.1:5173,http://localhost:5173"

    # ---- integrations ----
    kaspi_adapter: Literal["mock", "manual"] = "manual"
    # Kaspi gives the employer a limited time to answer a candidate's response (reported: 48 h; verify in the app).
    # We cannot read Kaspi's timer, so this is an estimate that the operator can sync with the app's countdown.
    kaspi_reply_deadline_hours: float = 48.0
    kaspi_deadline_warn_hours: float = 12.0  # "soon": alert when this many hours are left
    kaspi_deadline_urgent_hours: float = 4.0  # "urgent": second alert
    whatsapp_provider: Literal["mock", "click_to_chat", "cloud_api"] = "mock"
    # Two-key arming: nothing leaves the machine unless BOTH this flag AND the dashboard "Live" toggle are on.
    allow_live_sending: bool = False

    supervisor_phones: str = ""  # comma-separated E.164 allowlist of supervisors (report recipients)
    operator_phone: str = ""  # optional: receives OPERATOR_ALERT messages
    alert_webhook_url: str = ""  # optional: POST JSON alerts here (ntfy/Slack/Telegram bridge)

    wa_cloud_token: str = ""
    wa_phone_number_id: str = ""
    wa_api_version: str = "v21.0"  # verify the current version in Meta docs
    wa_graph_base: str = "https://graph.facebook.com"
    wa_report_template_name: str = ""  # approved UTILITY template with 2 body params: {{1}} full name, {{2}} city
    wa_report_template_lang: str = "ru"
    wa_webhook_verify_token: str = ""
    wa_app_secret: str = ""  # used to verify X-Hub-Signature-256 on webhooks

    # ---- behaviour ----
    default_mode: Literal["MANUAL", "SEMI_AUTO", "AUTO"] = "MANUAL"
    timezone: str = "Asia/Almaty"
    quiet_hours_start: str = "22:00"  # no outbound messages between start and end (local time); "" disables
    quiet_hours_end: str = "08:00"
    outbound_per_minute: int = 8
    candidate_min_interval_seconds: int = 20
    candidate_max_per_day: int = 12
    followup_after_hours: float = 20.0
    followup_max: int = 2
    kb_min_score: float = 0.34  # below this retrieval score a KB hit is not used as an answer
    auto_confidence: float = 0.6  # calibrated on tests/test_kb_calibration.py: irrelevant queries score < 0.4
    registration_requires_interview: bool = False

    # ---- LLM ----
    llm_provider_chain: str = "rule_based"  # e.g. "ollama,openrouter,anthropic,rule_based"
    llm_send_pii_to_external: bool = False
    llm_timeout_seconds: float = 30.0
    llm_failure_threshold: int = 3  # consecutive failures before a provider is skipped (circuit breaker)
    llm_cooldown_seconds: int = 120

    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"  # cheaper option: claude-haiku-5-5
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    anthropic_server_fallbacks: bool = True

    openrouter_api_key: str = ""
    openrouter_model: str = "deepseek/deepseek-chat"
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-chat"
    deepseek_base_url: str = "https://api.deepseek.com"

    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str = "https://api.openai.com/v1"

    ollama_base_url: str = "http://127.0.0.1:11434/v1"
    ollama_model: str = "qwen2.5:7b"

    # ---- worker ----
    worker_poll_seconds: float = 1.0
    kaspi_poll_seconds: float = 30.0
    heartbeat_seconds: float = 10.0
    heartbeat_stale_seconds: float = 45.0
    task_max_attempts: int = 5
    task_stale_seconds: int = 300
    sending_stale_seconds: int = 120
    log_level: str = "INFO"

    # ---- mock adapter ----
    mock_autogen: bool = False

    @field_validator("supervisor_phones", "operator_phone", mode="before")
    @classmethod
    def _strip(cls, v: object) -> object:
        return v.strip() if isinstance(v, str) else v

    # ---- helpers ----
    @property
    def supervisor_phone_list(self) -> list[str]:
        return [p.strip() for p in self.supervisor_phones.split(",") if p.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def provider_chain(self) -> list[str]:
        chain = [p.strip().lower() for p in self.llm_provider_chain.split(",") if p.strip()]
        return chain or ["rule_based"]

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "inbox").mkdir(parents=True, exist_ok=True)

    def safe_dict(self) -> dict[str, object]:
        """Settings for display: secrets are masked, never returned raw."""
        out: dict[str, object] = {}
        for name, value in self.model_dump().items():
            if any(s in name for s in ("token", "key", "secret")) and value:
                out[name] = "***set***"
            elif name == "database_url" and "@" in str(value):
                out[name] = "***set***"
            else:
                out[name] = value if not isinstance(value, Path) else str(value)
        return out


@lru_cache
def get_settings() -> Settings:
    """Load settings. RECRUITER_ENV_FILE (absolute path) lets the MCP server, API and worker — which may be
    started from different working directories (e.g. by Claude Desktop) — share ONE private .env, so none of
    them can silently run with different delivery settings (and no API key has to live in the MCP client config)."""
    env_file = os.environ.get("RECRUITER_ENV_FILE", "").strip() or ".env"
    return Settings(_env_file=env_file)


# Re-exported for typing convenience
__all__ = ["Settings", "get_settings", "Field"]
