"""OpenRouter / DeepSeek / OpenAI / Ollama through the shared OpenAI-compatible `/chat/completions` protocol.

(Claude is *not* called through this path — it uses the official SDK in anthropic_provider.py.)
"""

from __future__ import annotations

from typing import Any

import httpx

from .base import LLMError, LLMRequest, LLMResult, parse_json_loose, validate_against_schema


class OpenAICompatProvider:
    def __init__(
        self,
        name: str,
        *,
        base_url: str,
        api_key: str,
        model: str,
        is_external: bool,
        timeout: float = 30.0,
        needs_key: bool = True,
        client: httpx.Client | None = None,
    ):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.is_external = is_external
        self.timeout = timeout
        self._needs_key = needs_key
        self._client = client

    @property
    def configured(self) -> bool:
        return bool(self.api_key) or not self._needs_key

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self.timeout)
        return self._client

    def _post(self, body: dict[str, Any]) -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            return self._http().post(f"{self.base_url}/chat/completions", json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise LLMError(f"{self.name} connection problem: {type(exc).__name__}", provider=self.name) from exc

    def complete_json(self, req: LLMRequest) -> LLMResult:
        system = req.system
        if req.schema:
            system += "\n\nAnswer with ONE JSON object only (no prose, no markdown) matching this JSON Schema:\n"
            import json as _json

            system += _json.dumps(req.schema, ensure_ascii=False)
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": req.user}],
            "max_tokens": req.max_tokens,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        resp = self._post(body)
        if resp.status_code == 400:  # some backends do not support response_format: retry once without it
            body.pop("response_format", None)
            resp = self._post(body)
        if resp.status_code in (401, 403):
            raise LLMError(f"{self.name} authentication failed", provider=self.name)
        if resp.status_code == 429:
            raise LLMError(f"{self.name} rate limit", provider=self.name)
        if resp.status_code >= 400:
            raise LLMError(f"{self.name} HTTP {resp.status_code}", provider=self.name)
        try:
            payload = resp.json()
            text = payload["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"{self.name} returned an unexpected payload", provider=self.name) from exc
        data = parse_json_loose(text)
        validate_against_schema(data, req.schema)
        usage = payload.get("usage") or {}
        return LLMResult(
            data=data,
            provider=self.name,
            model=payload.get("model", self.model),
            usage={
                "input_tokens": int(usage.get("prompt_tokens", 0) or 0),
                "output_tokens": int(usage.get("completion_tokens", 0) or 0),
            },
            raw_text=text,
        )
