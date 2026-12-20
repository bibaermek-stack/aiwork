"""LLM layer: provider adapters, router fallback, circuit breaker and PII minimisation (no real API calls)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from recruiter.llm.anthropic_provider import AnthropicProvider
from recruiter.llm.base import (
    LLMError,
    LLMRefusal,
    LLMRequest,
    LLMResult,
    parse_json_loose,
    validate_against_schema,
)
from recruiter.llm.openai_compat import OpenAICompatProvider
from recruiter.llm.router import LLMRouter

from .helpers import make_settings

SCHEMA = {
    "type": "object",
    "properties": {"intent": {"type": "string", "enum": ["faq", "other"]}, "confidence": {"type": "number"}},
    "required": ["intent"],
}


class FakeProvider:
    def __init__(self, name, *, external, behavior="ok", data=None):
        self.name, self.is_external, self.behavior = name, external, behavior
        self.data = data or {"intent": "faq", "confidence": 0.9}
        self.seen: list[LLMRequest] = []

    @property
    def configured(self):
        return True

    def complete_json(self, req):
        self.seen.append(req)
        if self.behavior == "fail":
            raise LLMError("boom", provider=self.name)
        if self.behavior == "crash":
            raise RuntimeError("bug in provider")
        return LLMResult(data=self.data, provider=self.name, model="fake")


def router(tmp_path, providers, chain, clock=None, **over):
    cfg = make_settings(tmp_path, llm_provider_chain=chain, llm_failure_threshold=2, llm_cooldown_seconds=60, **over)
    return LLMRouter(cfg, providers=providers, clock=clock or (lambda: 0.0))


def ask(r, **kw):
    return r.complete_json(task="t", system="s", user=kw.pop("user", "hello"), schema=SCHEMA, **kw)


# ------------------------------------------------------------------ parsing helpers


def test_parse_json_loose_handles_fences_and_prose():
    assert parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_loose('Sure! {"a": 1} hope it helps') == {"a": 1}
    with pytest.raises(LLMError):
        parse_json_loose("no json here")
    with pytest.raises(LLMError):
        parse_json_loose("[1, 2]")


def test_schema_validation_rejects_bad_output():
    validate_against_schema({"intent": "faq"}, SCHEMA)
    with pytest.raises(LLMError):
        validate_against_schema({}, SCHEMA)
    with pytest.raises(LLMError):
        validate_against_schema({"intent": "hack"}, SCHEMA)
    with pytest.raises(LLMError):
        validate_against_schema({"intent": "faq", "confidence": "high"}, SCHEMA)


# ------------------------------------------------------------------ router


def test_router_falls_through_failing_providers(tmp_path):
    a, b = FakeProvider("a", external=False, behavior="fail"), FakeProvider("b", external=False)
    r = router(tmp_path, {"a": a, "b": b}, "a,b,rule_based")
    res = ask(r)
    assert res and res.provider == "b" and r.last_used == "b"


def test_router_returns_none_when_everything_fails_so_rule_based_takes_over(tmp_path):
    r = router(tmp_path, {"a": FakeProvider("a", external=False, behavior="fail")}, "a,rule_based")
    assert ask(r) is None
    r2 = router(tmp_path, {"a": FakeProvider("a", external=False, behavior="crash")}, "a")
    assert ask(r2) is None  # a buggy provider never takes the pipeline down


def test_circuit_breaker_opens_and_recovers(tmp_path):
    t = {"now": 0.0}
    bad = FakeProvider("a", external=False, behavior="fail")
    r = router(tmp_path, {"a": bad}, "a", clock=lambda: t["now"])
    ask(r), ask(r)
    assert len(bad.seen) == 2 and r.status()[0].state == "open"
    ask(r)
    assert len(bad.seen) == 2  # skipped while open
    t["now"] = 61.0
    bad.behavior = "ok"
    assert ask(r) is not None and r.status()[0].state == "ok"


def test_external_provider_never_gets_raw_pii(tmp_path):
    ext, local = FakeProvider("ext", external=True), FakeProvider("loc", external=False)
    r = router(tmp_path, {"ext": ext, "loc": local}, "ext,loc")
    ask(r, user="Позвоните +7 701 123 45 67 или aidos@example.com, я Айдос Нуров", known_names=["Айдос Нуров"])
    sent = ext.seen[0].user
    assert "123 45 67" not in sent and "aidos@example.com" not in sent and "Айдос" not in sent


def test_pii_needing_task_skips_external_and_uses_local(tmp_path):
    ext, local = FakeProvider("ext", external=True), FakeProvider("loc", external=False)
    r = router(tmp_path, {"ext": ext, "loc": local}, "ext,loc")
    res = ask(r, user="Меня зовут Айдос Нуров", needs_pii=True)
    assert res.provider == "loc" and ext.seen == [] and local.seen[0].user == "Меня зовут Айдос Нуров"
    assert r.status()[0].extra == {} and r._h("ext").skipped_pii == 1


def test_pii_opt_in_allows_external(tmp_path):
    ext = FakeProvider("ext", external=True)
    r = router(tmp_path, {"ext": ext}, "ext", llm_send_pii_to_external=True)
    assert ask(r, user="Меня зовут Айдос", needs_pii=True) is not None


def test_unconfigured_provider_is_skipped(tmp_path):
    cfg = make_settings(tmp_path, llm_provider_chain="anthropic,openrouter,rule_based")
    r = LLMRouter(cfg)  # no API keys in the test environment
    assert ask(r) is None
    assert {s.state for s in r.status()} == {"not_configured"}


# ------------------------------------------------------------------ Anthropic (official SDK, fake client)


def _msg(text, stop="end_turn"):
    return SimpleNamespace(
        stop_reason=stop, content=[SimpleNamespace(type="text", text=text)], model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=11, output_tokens=7),
    )


class FakeAnthropic:
    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._beta))
        self.messages = SimpleNamespace(create=self._std)

    def _next(self):
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def _beta(self, **kw):
        self.calls.append(("beta", kw))
        return self._next()

    def _std(self, **kw):
        self.calls.append(("std", kw))
        return self._next()


def _bad_request():
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.BadRequestError("bad", response=httpx.Response(400, request=req), body=None)


def _provider(tmp_path, script, **over):
    fake = FakeAnthropic(script)
    return AnthropicProvider(make_settings(tmp_path, anthropic_api_key="k", **over), client=fake), fake


def test_anthropic_request_shape(tmp_path):
    p, fake = _provider(tmp_path, [_msg('{"intent": "faq", "confidence": 0.8}')])
    res = p.complete_json(LLMRequest("t", "sys", "usr", SCHEMA))
    kind, kw = fake.calls[0]
    assert kind == "beta" and kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    assert kw["model"] == "claude-opus-5-5"
    assert kw["output_config"]["effort"] == "low" and kw["output_config"]["format"]["type"] == "json_schema"
    for forbidden in ("temperature", "top_p", "top_k", "tool_choice", "budget_tokens"):
        assert forbidden not in kw
    assert "thinking" not in kw  # Opus 5.5 cannot disable thinking; we leave the default
    assert res.data["intent"] == "faq" and res.usage == {"input_tokens": 11, "output_tokens": 7}


def test_anthropic_refusal_is_not_read_as_content(tmp_path):
    p, _ = _provider(tmp_path, [_msg("", stop="refusal")])
    with pytest.raises(LLMRefusal):
        p.complete_json(LLMRequest("t", "s", "u", SCHEMA))


def test_anthropic_drops_fallbacks_when_rejected(tmp_path):
    p, fake = _provider(tmp_path, [_bad_request(), _msg('{"intent": "faq"}'), _msg('{"intent": "other"}')])
    assert p.complete_json(LLMRequest("t", "s", "u", SCHEMA)).data["intent"] == "faq"
    assert [c[0] for c in fake.calls] == ["beta", "std"]
    p.complete_json(LLMRequest("t", "s", "u", SCHEMA))
    assert fake.calls[-1][0] == "std"  # remembered: no more fallback parameters


@pytest.mark.parametrize(
    "exc",
    [
        anthropic.APIConnectionError(request=httpx.Request("POST", "https://x")),
        anthropic.APITimeoutError(request=httpx.Request("POST", "https://x")),
    ],
)
def test_anthropic_connection_errors_become_llm_errors(tmp_path, exc):
    p, _ = _provider(tmp_path, [exc])
    with pytest.raises(LLMError):
        p.complete_json(LLMRequest("t", "s", "u", SCHEMA))


def test_anthropic_invalid_output_rejected(tmp_path):
    p, _ = _provider(tmp_path, [_msg('{"intent": "hack"}')])
    with pytest.raises(LLMError):
        p.complete_json(LLMRequest("t", "s", "u", SCHEMA))


# ------------------------------------------------------------------ OpenAI-compatible (httpx MockTransport)


def _oa(handler, **kw):
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return OpenAICompatProvider("deepseek", base_url="https://api.example.invalid/v1", api_key="k", model="m",
                                is_external=True, client=client, **kw)


def _ok(content):
    return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": content}}],
                                     "usage": {"prompt_tokens": 5, "completion_tokens": 3}})


def test_openai_compat_success_and_headers():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return _ok('```json\n{"intent": "faq"}\n```')

    res = _oa(handler).complete_json(LLMRequest("t", "s", "u", SCHEMA))
    assert res.data == {"intent": "faq"} and seen["auth"] == "Bearer k"
    assert seen["body"]["messages"][0]["role"] == "system" and "JSON Schema" in seen["body"]["messages"][0]["content"]


def test_openai_compat_retries_without_response_format_on_400():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(400, json={"error": "x"}) if len(bodies) == 1 else _ok('{"intent": "faq"}')

    assert _oa(handler).complete_json(LLMRequest("t", "s", "u", SCHEMA)).data["intent"] == "faq"
    assert "response_format" in bodies[0] and "response_format" not in bodies[1]


@pytest.mark.parametrize("status", [401, 429, 500])
def test_openai_compat_errors(status):
    with pytest.raises(LLMError):
        _oa(lambda r: httpx.Response(status)).complete_json(LLMRequest("t", "s", "u", SCHEMA))


def test_openai_compat_network_error():
    def handler(request):
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(LLMError):
        _oa(handler).complete_json(LLMRequest("t", "s", "u", SCHEMA))


def test_ollama_needs_no_key_and_is_local():
    p = OpenAICompatProvider("ollama", base_url="http://127.0.0.1:11434/v1", api_key="", model="m",
                             is_external=False, needs_key=False)
    assert p.configured and not p.is_external
