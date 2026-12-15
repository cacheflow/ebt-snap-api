"""/privacy says the app doesn't store queries, so they must not reach the logs."""

import logging

import pytest

from app import database
from main import create_app


def test_access_log_drops_query_strings(caplog: pytest.LogCaptureFixture) -> None:
    create_app()
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "203.0.113.1:5000",
            "GET",
            "/stores?city=Glendale&zip_code=91205",
            "1.1",
            200,
        )
    assert caplog.messages == ['203.0.113.1:5000 - "GET /stores HTTP/1.1" 200']


def test_engine_hides_parameters_in_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost/db")
    database.get_engine.cache_clear()
    try:
        assert database.get_engine().hide_parameters is True
    finally:
        database.get_engine.cache_clear()
