"""Application container (no module-level globals): everything the API, MCP server and worker share."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings, get_settings
from .db import Database
from .integrations.base import KaspiAdapter, WhatsAppProvider
from .integrations.kaspi import ManualInboxAdapter, MockKaspiAdapter
from .integrations.whatsapp import ClickToChatWhatsApp, CloudApiWhatsApp, MockWhatsApp
from .llm.router import LLMRouter
from .services.settings_service import RuntimeSettings


@dataclass
class AppContext:
    settings: Settings
    db: Database
    runtime: RuntimeSettings
    llm: LLMRouter
    kaspi: KaspiAdapter
    whatsapp: WhatsAppProvider


def build_whatsapp(settings: Settings) -> WhatsAppProvider:
    if settings.whatsapp_provider == "cloud_api":
        return CloudApiWhatsApp(settings)
    if settings.whatsapp_provider == "click_to_chat":
        return ClickToChatWhatsApp()
    return MockWhatsApp()


def build_kaspi(settings: Settings) -> KaspiAdapter:
    if settings.kaspi_adapter == "mock":
        return MockKaspiAdapter()
    return ManualInboxAdapter(settings.data_dir / "inbox")


def build_app(
    settings: Settings | None = None,
    *,
    db: Database | None = None,
    kaspi: KaspiAdapter | None = None,
    whatsapp: WhatsAppProvider | None = None,
    llm: LLMRouter | None = None,
    create_tables: bool = True,
) -> AppContext:
    cfg = settings or get_settings()
    cfg.ensure_dirs()
    database = db or Database(cfg.database_url)
    if create_tables:
        database.create_all()
    return AppContext(
        settings=cfg,
        db=database,
        runtime=RuntimeSettings(cfg),
        llm=llm or LLMRouter(cfg),
        kaspi=kaspi or build_kaspi(cfg),
        whatsapp=whatsapp or build_whatsapp(cfg),
    )
