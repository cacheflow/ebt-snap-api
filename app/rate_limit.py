"""Per-client rate limiting for every route, including /mcp.

A token bucket per client: up to RATE_LIMIT_BURST requests at once, refilled at
RATE_LIMIT_PER_MINUTE. RATE_LIMIT_PER_MINUTE=0 turns it off.

Buckets live in this process's memory, so the limits are PER PROCESS/REPLICA:
with N uvicorn workers or Railway replicas a client can get up to N times the
configured rate, and a restart resets everyone.
"""

import math
import os
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import ip_address

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

EXEMPT_PATHS = frozenset({"/health"})

# Upper bound on memory if someone cycles through addresses; the least recently
# seen clients are forgotten first.
MAX_CLIENTS = 10_000

# JSON-RPC reserves -32000..-32099 for server-defined errors.
JSONRPC_RATE_LIMITED = -32029


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from None


@dataclass(frozen=True)
class RateLimit:
    per_minute: int = 60
    burst: int = 20

    @classmethod
    def from_env(cls) -> "RateLimit":
        return cls(
            per_minute=_env_int("RATE_LIMIT_PER_MINUTE", cls.per_minute),
            # A bucket that can't hold one token would reject everything.
            burst=max(1, _env_int("RATE_LIMIT_BURST", cls.burst)),
        )

    @property
    def enabled(self) -> bool:
        return self.per_minute > 0


def _valid_ip(value: str) -> str | None:
    try:
        return str(ip_address(value.strip()))
    except ValueError:
        return None


def client_id(scope: Scope) -> str:
    """The caller's IP: Cloudflare's header, then the proxy's, then the peer.

    These headers are only trustworthy when the request came through the proxy
    that sets them. A request sent straight to the Railway domain can carry any
    CF-Connecting-IP it likes, so this is a fairness limit, not a defence
    against a determined attacker, unless that domain is disabled.
    """
    headers = Headers(scope=scope)
    candidates = (
        headers.get("cf-connecting-ip", ""),
        headers.get("x-forwarded-for", "").split(",")[0],
    )
    for candidate in candidates:
        if ip := _valid_ip(candidate):
            return ip
    peer = scope.get("client")
    return peer[0] if peer else "unknown"


class RateLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        limit: RateLimit,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.burst = limit.burst
        self.per_second = limit.per_minute / 60
        self.clock = clock
        # client -> (tokens, last seen), least recently seen first. Only touched
        # from the event loop with no awaits in between, so it needs no lock.
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def _take(self, client: str) -> int:
        """Spend a token. Returns 0, or the seconds to wait if there is none."""
        now = self.clock()
        self._forget_idle(now)

        tokens, last_seen = self._buckets.pop(client, (float(self.burst), now))
        tokens = min(self.burst, tokens + (now - last_seen) * self.per_second)
        allowed = tokens >= 1
        self._buckets[client] = (tokens - 1 if allowed else tokens, now)

        if len(self._buckets) > MAX_CLIENTS:
            self._buckets.popitem(last=False)
        return 0 if allowed else max(1, math.ceil((1 - tokens) / self.per_second))

    def _forget_idle(self, now: float) -> None:
        # After this long a bucket is full again, i.e. same as having none.
        refill_time = self.burst / self.per_second
        while self._buckets:
            client, (_, last_seen) = next(iter(self._buckets.items()))
            if now - last_seen < refill_time:
                break
            del self._buckets[client]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in EXEMPT_PATHS:
            await self.app(scope, receive, send)
            return

        retry_after = self._take(client_id(scope))
        if not retry_after:
            await self.app(scope, receive, send)
            return

        response = _too_many_requests(scope["path"], retry_after)
        await response(scope, receive, send)


def _too_many_requests(path: str, retry_after: int) -> JSONResponse:
    message = f"Rate limit exceeded. Retry in {retry_after} seconds."
    if path.rstrip("/") == "/mcp":
        # Streamable HTTP lets an HTTP error carry a JSON-RPC error. The SDK uses
        # this id for errors it can't tie to a request; we don't parse the body
        # of a request we're rejecting, so neither can we.
        body = {
            "jsonrpc": "2.0",
            "id": "server-error",
            "error": {
                "code": JSONRPC_RATE_LIMITED,
                "message": message,
                "data": {"retryAfterSeconds": retry_after},
            },
        }
    else:
        body = {"detail": message}  # same shape as FastAPI's own errors
    return JSONResponse(
        body, status_code=429, headers={"Retry-After": str(retry_after)}
    )
