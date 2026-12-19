"""HTTP hardening middleware: request body size cap and baseline security headers."""

import os

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

DEFAULT_MAX_REQUEST_BODY_BYTES = 64 * 1024  # 64 KiB; MCP tool calls are < 4 KiB.
JSONRPC_INVALID_REQUEST = -32600

SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("x-content-type-options", "nosniff"),
    ("referrer-policy", "no-referrer"),
    ("x-frame-options", "DENY"),
)


def max_request_body_bytes_from_env() -> int:
    raw = os.getenv("MAX_REQUEST_BODY_BYTES", "").strip()
    if not raw:
        return DEFAULT_MAX_REQUEST_BODY_BYTES
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(
            f"MAX_REQUEST_BODY_BYTES must be an integer, got {raw!r}"
        ) from None
    return max(1, value)


def _payload_too_large(path: str) -> JSONResponse:
    message = "Request body too large."
    if path.rstrip("/") == "/mcp":
        body = {
            "jsonrpc": "2.0",
            "id": "server-error",
            "error": {"code": JSONRPC_INVALID_REQUEST, "message": message},
        }
    else:
        body = {"detail": message}
    return JSONResponse(body, status_code=413)


class BodySizeLimitMiddleware:
    """Reject HTTP requests whose body exceeds `max_bytes` with 413."""

    def __init__(
        self, app: ASGIApp, max_bytes: int = DEFAULT_MAX_REQUEST_BODY_BYTES
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_length = headers.get("content-length")
        if content_length is not None:
            try:
                declared = int(content_length)
            except ValueError:
                declared = -1
            if declared < 0 or declared > self.max_bytes:
                response = _payload_too_large(scope["path"])
                await response(scope, receive, send)
                return

        if scope.get("method", "GET") in {"GET", "HEAD", "OPTIONS"} and content_length is None:
            await self.app(scope, receive, send)
            return

        chunks: list[bytes] = []
        received = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] == "http.request":
                chunk = message.get("body", b"")
                received += len(chunk)
                if received > self.max_bytes:
                    response = _payload_too_large(scope["path"])
                    await response(scope, receive, send)
                    return
                if chunk:
                    chunks.append(chunk)
                if not message.get("more_body", False):
                    break

        body = b"".join(chunks)
        sent_body = False

        async def replay_receive() -> Message:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        await self.app(scope, replay_receive, send)


class SecurityHeadersMiddleware:
    """Attach baseline defensive headers to every HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS:
                    if name not in headers:
                        headers.append(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)
