"""Request-body size cap (pure ASGI, so it also protects the unauthenticated webhook).

Without it a single huge POST would be read into memory before FastAPI even validates the token or the HMAC.
Content-Length is checked first; bodies without it (chunked) are counted as they stream in.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]

_BODY = json.dumps({"detail": "Request body is too large"}).encode()


class BodyLimitMiddleware:
    """`overrides` maps a path prefix to its own limit (e.g. the WhatsApp-export upload may be tens of MB)."""

    def __init__(self, app: Callable[..., Awaitable[None]], *, default_max: int = 1_000_000,
                 overrides: dict[str, int] | None = None) -> None:
        self.app = app
        self.default_max = default_max
        self.overrides = overrides or {}

    def _limit_for(self, path: str) -> int:
        best = self.default_max
        for prefix, limit in self.overrides.items():
            if path.startswith(prefix):
                best = max(best, limit)
        return best

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        limit = self._limit_for(scope.get("path", ""))
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = True
            if too_big:
                await self._reject(send)
                return

        seen = 0
        exceeded = False

        async def counting_receive() -> Message:
            nonlocal seen, exceeded
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    exceeded = True
                    return {"type": "http.request", "body": b"", "more_body": False}  # stop reading; the response is replaced below
            return message

        started = finished = False

        async def guarded_send(message: Message) -> None:
            nonlocal started, finished
            if exceeded:
                # whatever the app answered (FastAPI would say 400/422 for the truncated body) is replaced by one clean 413
                if message["type"] == "http.response.start" and not started:
                    started = True
                    await self._reject_start(send)
                elif message["type"] == "http.response.body" and started and not finished:
                    finished = True
                    await send({"type": "http.response.body", "body": _BODY})
                return
            await send(message)

        await self.app(scope, counting_receive, guarded_send)

    @staticmethod
    async def _reject_start(send: Send) -> None:
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(_BODY)).encode()),
                                (b"connection", b"close")]})

    async def _reject(self, send: Send) -> None:
        await self._reject_start(send)
        await send({"type": "http.response.body", "body": _BODY})
