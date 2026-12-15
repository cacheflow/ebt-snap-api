import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.delenv("CONTACT_EMAIL", raising=False)
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("RATE_LIMIT_PER_MINUTE", "0")
    with TestClient(create_app()) as client:
        yield client


def test_home_page(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "https://snapapi.com/mcp" in response.text
    for href in ("/privacy", "/docs", "https://github.com/cacheflow/ebt-snap-api"):
        assert f'href="{href}"' in response.text


def test_privacy_page(client: TestClient) -> None:
    response = client.get("/privacy")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert re.search(r"Effective \w+ \d+, \d{4}", response.text)
    for processor in ("Cloudflare", "Railway", "Supabase"):
        assert processor in response.text


def test_privacy_contact(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "ebt-snap-api/issues" in client.get("/privacy").text

    monkeypatch.setenv("CONTACT_EMAIL", "hi@example.com")
    assert 'href="mailto:hi@example.com"' in client.get("/privacy").text


@pytest.mark.parametrize("path", ["/", "/privacy"])
def test_pages_are_self_contained_and_set_no_cookies(
    client: TestClient, path: str
) -> None:
    response = client.get(path)

    assert "set-cookie" not in response.headers
    assert not re.search(r"<script|<img|<link|\bsrc=|url\(|@import", response.text)
    assert client.head(path).status_code == 200


def test_pages_do_not_shadow_the_mcp_mount(client: TestClient) -> None:
    response = client.post(
        "/mcp",
        headers={"accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert len(response.json()["result"]["tools"]) == 4
