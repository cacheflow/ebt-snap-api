"""Keep search terms out of the logs.

uvicorn logs the full request target of every request at INFO, so a REST search
would be written out as e.g. "GET /stores?city=Glendale&zip_code=91205". /privacy
says the app doesn't store queries, so drop the query string. MCP arguments
travel in the POST body, which uvicorn doesn't log.
"""

import logging


def _strip_query_string(record: logging.LogRecord) -> bool:
    # uvicorn.access args: (client_addr, method, full_path, http_version, status)
    if isinstance(record.args, tuple) and len(record.args) == 5:
        client, method, target, version, status = record.args
        path = str(target).partition("?")[0]
        record.args = (client, method, path, version, status)
    return True


def redact_access_log() -> None:
    # addFilter ignores a filter that's already there, so this is idempotent.
    logging.getLogger("uvicorn.access").addFilter(_strip_query_string)
