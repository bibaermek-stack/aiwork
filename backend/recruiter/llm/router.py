"""Provider chain with circuit breaker, PII minimisation and graceful degradation to the rule-based path.

`complete_json` returns None when no provider produced a valid answer — callers then use their deterministic
rule-based logic. The system therefore keeps working with no API keys, no network and no GPU.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings
from ..safety import redact_pii_for_external
from .anthropic_provider import AnthropicProvider
from .base import LLMError, LLMRequest, LLMResult, Provider
from .openai_compat import OpenAICompatProvider

log = logging.getLogger("recruiter.llm")


@dataclass
class _Health:
    failures: int = 0
    open_until: float = 0.0
    last_error: str = ""
    calls: int = 0
    skipped_pii: int = 0
    last_ok: float | None = None


@dataclass
class RouterStatus:
    name: str
    external: bool
    configured: bool
    state: str  # ok | open (circuit breaker) | not_configured
    failures: int
    last_error: str
    calls: int
    skipped_pii: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


def build_providers(settings: Settings) -> dict[str, Provider]:
    t = settings.llm_timeout_seconds
    return {
        "anthropic": AnthropicProvider(settings),
        "openrouter": OpenAICompatProvider(
            "openrouter", base_url=settings.openrouter_base_url, api_key=settings.openrouter_api_key,
            model=settings.openrouter_model, is_external=True, timeout=t,
        ),
        "deepseek": OpenAICompatProvider(
            "deepseek", base_url=settings.deepseek_base_url, api_key=settings.deepseek_api_key,
            model=settings.deepseek_model, is_external=True, timeout=t,
        ),
        "openai": OpenAICompatProvider(
            "openai", base_url=settings.openai_base_url, api_key=settings.openai_api_key,
            model=settings.openai_model, is_external=True, timeout=t,
        ),
        "ollama": OpenAICompatProvider(
            "ollama", base_url=settings.ollama_base_url, api_key="", model=settings.ollama_model,
            is_external=False, timeout=max(t, 60.0), needs_key=False,
        ),
    }


class LLMRouter:
    def __init__(
        self,
        settings: Settings,
        providers: dict[str, Provider] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.cfg = settings
        self.providers = providers if providers is not None else build_providers(settings)
        self._clock = clock
        self._health: dict[str, _Health] = {}
        self.last_used: str | None = None

    def _h(self, name: str) -> _Health:
        return self._health.setdefault(name, _Health())

    @property
    def chain(self) -> list[str]:
        return [n for n in self.cfg.provider_chain if n != "rule_based"]

    def _prepare(self, req: LLMRequest, provider: Provider, needs_pii: bool, known_names: list[str] | None) -> LLMRequest | None:
        """Return the request to send to `provider`, or None if it must not receive this data."""
        if not provider.is_external or self.cfg.llm_send_pii_to_external:
            return req
        if needs_pii:
            return None  # e.g. extracting a person's name: only local models (or explicit opt-in) may see it
        return LLMRequest(
            task=req.task, system=req.system, schema=req.schema, max_tokens=req.max_tokens,
            user=redact_pii_for_external(req.user, known_names),
        )

    def complete_json(
        self,
        *,
        task: str,
        system: str,
        user: str,
        schema: dict[str, Any] | None = None,
        needs_pii: bool = False,
        known_names: list[str] | None = None,
        max_tokens: int = 700,
    ) -> LLMResult | None:
        req = LLMRequest(task=task, system=system, user=user, schema=schema, max_tokens=max_tokens)
        now = self._clock()
        for name in self.chain:
            provider = self.providers.get(name)
            if provider is None or not provider.configured:
                continue
            h = self._h(name)
            if h.open_until > now:
                continue
            out_req = self._prepare(req, provider, needs_pii, known_names)
            if out_req is None:
                h.skipped_pii += 1
                continue
            h.calls += 1
            try:
                result = provider.complete_json(out_req)
            except LLMError as exc:
                h.failures += 1
                h.last_error = str(exc)[:200]
                if h.failures >= self.cfg.llm_failure_threshold:
                    h.open_until = now + self.cfg.llm_cooldown_seconds
                    log.warning("LLM provider %s circuit opened for %ss: %s", name, self.cfg.llm_cooldown_seconds, exc)
                continue
            except Exception as exc:  # noqa: BLE001 - a buggy provider must never take the pipeline down
                h.failures += 1
                h.last_error = f"unexpected {type(exc).__name__}"
                if h.failures >= self.cfg.llm_failure_threshold:
                    h.open_until = now + self.cfg.llm_cooldown_seconds
                continue
            h.failures = 0
            h.last_ok = now
            self.last_used = name
            return result
        self.last_used = None
        return None

    def status(self) -> list[RouterStatus]:
        now = self._clock()
        out: list[RouterStatus] = []
        for name in self.chain:
            p = self.providers.get(name)
            h = self._h(name)
            if p is None or not p.configured:
                state = "not_configured"
            elif h.open_until > now:
                state = "open"
            else:
                state = "ok"
            out.append(
                RouterStatus(name, bool(p and p.is_external), bool(p and p.configured), state, h.failures,
                             h.last_error, h.calls, h.skipped_pii)
            )
        return out
