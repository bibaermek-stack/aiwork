"""LLM provider contract shared by Claude / OpenRouter / DeepSeek / OpenAI / Ollama / fakes."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Protocol


class LLMError(Exception):
    """Provider failure. `retryable` tells the router whether another provider should be tried (always true today)."""

    def __init__(self, message: str, *, provider: str = "", retryable: bool = True):
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class LLMRefusal(LLMError):
    """The model declined the request (e.g. `stop_reason == "refusal"`). Not a reason to retry the same provider."""


@dataclass
class LLMRequest:
    task: str
    system: str
    user: str
    schema: dict[str, Any] | None = None
    max_tokens: int = 700


@dataclass
class LLMResult:
    data: dict[str, Any]
    provider: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    raw_text: str = ""


class Provider(Protocol):
    name: str
    is_external: bool  # True when candidate text leaves the machine/LAN

    @property
    def configured(self) -> bool: ...

    def complete_json(self, req: LLMRequest) -> LLMResult: ...


_JSON_BLOCK = re.compile(r"\{.*\}", re.DOTALL)


def parse_json_loose(text: str) -> dict[str, Any]:
    """Parse a JSON object from model output, tolerating ```json fences and leading/trailing prose."""
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE).strip()
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        m = _JSON_BLOCK.search(text)
        if not m:
            raise LLMError("Model did not return JSON") from None
        try:
            obj = json.loads(m.group(0))
        except json.JSONDecodeError as exc:
            raise LLMError(f"Invalid JSON from model: {exc}") from None
    if not isinstance(obj, dict):
        raise LLMError("Model JSON is not an object")
    return obj


def validate_against_schema(data: dict[str, Any], schema: dict[str, Any] | None) -> None:
    """Minimal structural validation (required keys, simple types, enums) — enough to reject malformed output."""
    if not schema:
        return
    props: dict[str, Any] = schema.get("properties", {})
    for key in schema.get("required", []):
        if key not in data:
            raise LLMError(f"Model JSON misses required field '{key}'")
    type_map = {"string": str, "number": (int, float), "integer": int, "boolean": bool, "array": list, "object": dict}
    for key, spec in props.items():
        if key not in data or data[key] is None:
            continue
        t = spec.get("type")
        types = [t] if isinstance(t, str) else (t or [])
        if "null" in types and data[key] is None:
            continue
        py = tuple(type_map[x] for x in types if x in type_map)
        if py and not isinstance(data[key], py):
            raise LLMError(f"Field '{key}' has the wrong type")
        if "enum" in spec and data[key] not in spec["enum"]:
            raise LLMError(f"Field '{key}' has a value outside the allowed set")
