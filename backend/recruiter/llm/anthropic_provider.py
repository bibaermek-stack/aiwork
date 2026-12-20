"""Claude via the official `anthropic` SDK (never an OpenAI-compatible shim).

Notes (Claude Opus 5.5 / current models):
* thinking cannot be disabled on Opus 5.5 -> effort is the only knob; we default to `low` for this chat workload.
* forced `tool_choice` is rejected -> we use structured output (`output_config.format`) instead of tools.
* the response can be `stop_reason == "refusal"` -> raised as LLMRefusal, never read as normal content.
* server-side fallbacks are enabled by default (configurable) and gracefully dropped if the API rejects them.
"""

from __future__ import annotations

import json
from typing import Any

import anthropic

from ..config import Settings
from .base import LLMError, LLMRefusal, LLMRequest, LLMResult, parse_json_loose, validate_against_schema

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AnthropicProvider:
    name = "anthropic"
    is_external = True

    def __init__(self, settings: Settings, client: anthropic.Anthropic | None = None):
        self.cfg = settings
        self.model = settings.anthropic_model
        self._use_fallbacks = settings.anthropic_server_fallbacks
        self._client = client
        self._configured = bool(settings.anthropic_api_key) or client is not None

    @property
    def configured(self) -> bool:
        return self._configured

    @property
    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            self._client = anthropic.Anthropic(
                api_key=self.cfg.anthropic_api_key, timeout=self.cfg.llm_timeout_seconds, max_retries=1
            )
        return self._client

    def _params(self, req: LLMRequest) -> dict[str, Any]:
        output_config: dict[str, Any] = {"effort": self.cfg.anthropic_effort}
        if req.schema:
            output_config["format"] = {"type": "json_schema", "schema": req.schema}
        return {
            "model": self.model,
            "max_tokens": max(req.max_tokens, 1500),  # room for (adaptive) thinking + the JSON answer
            "system": req.system,
            "messages": [{"role": "user", "content": req.user}],
            "output_config": output_config,
        }

    def _call(self, params: dict[str, Any], with_fallbacks: bool) -> Any:
        if with_fallbacks:
            return self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
        return self.client.messages.create(**params)

    def complete_json(self, req: LLMRequest) -> LLMResult:
        params = self._params(req)
        try:
            try:
                msg = self._call(params, self._use_fallbacks)
            except anthropic.BadRequestError:
                if not self._use_fallbacks:
                    raise
                self._use_fallbacks = False  # platform/model does not accept server-side fallbacks: stop sending
                msg = self._call(params, False)
        except anthropic.AuthenticationError as exc:
            raise LLMError("Anthropic authentication failed (check ANTHROPIC_API_KEY)", provider=self.name) from exc
        except anthropic.RateLimitError as exc:
            raise LLMError("Anthropic rate limit", provider=self.name) from exc
        except (anthropic.APITimeoutError, anthropic.APIConnectionError) as exc:
            raise LLMError(f"Anthropic connection problem: {type(exc).__name__}", provider=self.name) from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}", provider=self.name) from exc

        if getattr(msg, "stop_reason", None) == "refusal":
            raise LLMRefusal("Claude declined the request", provider=self.name)
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
        data = json.loads(text) if req.schema and text.strip().startswith("{") else parse_json_loose(text)
        validate_against_schema(data, req.schema)
        usage = {
            "input_tokens": getattr(msg.usage, "input_tokens", 0) or 0,
            "output_tokens": getattr(msg.usage, "output_tokens", 0) or 0,
        }
        return LLMResult(data=data, provider=self.name, model=getattr(msg, "model", self.model), usage=usage, raw_text=text)
