from collections.abc import Iterator

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app import rate_limit
from app.rate_limit import RateLimit, RateLimitMiddleware, client_id
from main import create_app

TOOLS_LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
MCP_HEADERS = {"accept": "application/json, text/event-stream"}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """A burst of 3, refilling one request every 10 seconds."""
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "6")
    monkeypatch.setenv("RATE_LIMIT_BURST", "3")
    with TestClient(create_app()) as client:
        yield client


def get(client: TestClient, ip: str = "203.0.113.1", path: str = "/openapi.json"):
    return client.get(path, headers={"CF-Connecting-IP": ip})


def test_under_the_limit_passes(client: TestClient) -> None:
    assert [get(client).status_code for _ in range(3)] == [200] * 3


def test_over_the_limit_gets_429_with_retry_after(client: TestClient) -> None:
    for _ in range(3):
        get(client)
    response = get(client)

    assert response.status_code == 429
    assert 1 <= int(response.headers["retry-after"]) <= 10
    assert "Rate limit exceeded" in response.json()["detail"]


def test_separate_ips_get_separate_buckets(client: TestClient) -> None:
    for _ in range(4):
        blocked = get(client, "203.0.113.1")

    assert blocked.status_code == 429
    assert get(client, "203.0.113.2").status_code == 200


def test_health_is_exempt(client: TestClient) -> None:
    assert {get(client, path="/health").status_code for _ in range(10)} == {200}
    # ...and didn't use up the bucket.
    assert get(client).status_code == 200


def test_zero_disables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "0")
    monkeypatch.setenv("RATE_LIMIT_BURST", "1")
    with TestClient(create_app()) as client:
        assert {get(client).status_code for _ in range(50)} == {200}


def test_mcp_gets_a_json_rpc_error(client: TestClient) -> None:
    def post():
        return client.post("/mcp", headers=MCP_HEADERS, json=TOOLS_LIST)

    assert [post().status_code for _ in range(3)] == [200] * 3
    response = post()

    assert response.status_code == 429
    assert "retry-after" in response.headers
    body = response.json()
    assert body["jsonrpc"] == "2.0"
    assert body["error"]["data"]["retryAfterSeconds"] >= 1


def test_real_mcp_client_gets_a_429_instead_of_hanging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "1")
    monkeypatch.setenv("RATE_LIMIT_BURST", "5")

    async def run() -> None:
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        with anyio.fail_after(5):
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url="http://test") as http,
                streamable_http_client("http://test/mcp", http_client=http) as streams,
                ClientSession(streams[0], streams[1]) as session,
            ):
                await session.initialize()
                for _ in range(10):
                    await session.list_tools()

    # The SDK raises from its task group, so the error arrives wrapped.
    with pytest.raises(BaseExceptionGroup) as caught:
        anyio.run(run)
    http_errors = caught.value.subgroup(httpx.HTTPStatusError)
    assert http_errors is not None
    error = http_errors
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    assert error.response.status_code == 429


def test_tokens_refill_and_idle_clients_are_forgotten() -> None:
    now = 0.0
    limiter = RateLimitMiddleware(
        app=None, limit=RateLimit(per_minute=60, burst=2), clock=lambda: now
    )
    assert [limiter._take("a") for _ in range(3)] == [0, 0, 1]
    now = 1.0
    assert [limiter._take("a") for _ in range(2)] == [0, 1]

    now = 60.0
    limiter._take("b")
    assert list(limiter._buckets) == ["b"]


def test_tracked_clients_are_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rate_limit, "MAX_CLIENTS", 3)
    limiter = RateLimitMiddleware(app=None, limit=RateLimit(), clock=lambda: 0.0)
    for client in "abcde":
        limiter._take(client)
    assert list(limiter._buckets) == ["c", "d", "e"]


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"cf-connecting-ip": "1.1.1.1", "x-forwarded-for": "2.2.2.2"}, "1.1.1.1"),
        ({"x-forwarded-for": "2.2.2.2, 3.3.3.3"}, "2.2.2.2"),
        ({"cf-connecting-ip": "junk", "x-forwarded-for": "2.2.2.2"}, "2.2.2.2"),
        ({"cf-connecting-ip": "2001:DB8::1"}, "2001:db8::1"),
        ({}, "9.9.9.9"),
    ],
)
def test_client_id_precedence(headers: dict[str, str], expected: str) -> None:
    raw = [(k.encode(), v.encode()) for k, v in headers.items()]
    scope = {"type": "http", "headers": raw, "client": ("9.9.9.9", 1234)}
    assert client_id(scope) == expected


def test_defaults_and_bad_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RATE_LIMIT_PER_MINUTE", raising=False)
    monkeypatch.delenv("RATE_LIMIT_BURST", raising=False)
    assert RateLimit.from_env() == RateLimit(per_minute=60, burst=20)

    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "lots")
    with pytest.raises(RuntimeError, match="RATE_LIMIT_PER_MINUTE"):
        RateLimit.from_env()
