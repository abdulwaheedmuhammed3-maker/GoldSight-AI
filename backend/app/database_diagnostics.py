"""Safe, read-only diagnostics for the configured PostgreSQL connection.

The diagnostic never returns the DSN, username, password, raw exception text,
or resolved IP addresses. It tests DNS, TCP reachability, PostgreSQL login,
and a trivial read-only query in that order.
"""
from __future__ import annotations

import os
import socket
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import psycopg


DNS_TIMEOUT_SECONDS = 5
TCP_TIMEOUT_SECONDS = 5
DATABASE_TIMEOUT_SECONDS = 6


def _failure(category: str, summary: str, *, exception_class: str | None = None) -> dict:
    result = {"status": "FAIL", "category": category, "summary": summary}
    if exception_class:
        result["exception_class"] = exception_class
    return result


def _configuration(dsn: str) -> dict:
    """Return only non-secret connection metadata from a PostgreSQL URI."""
    parsed = urlsplit(dsn)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("DATABASE_URL must use a PostgreSQL URI scheme.")
    host = parsed.hostname
    database = parsed.path.lstrip("/")
    if not host or not database:
        raise ValueError("DATABASE_URL must include a host and database name.")
    try:
        port = parsed.port or 5432
    except ValueError as exc:
        raise ValueError("DATABASE_URL contains an invalid port.") from exc
    if not 1 <= port <= 65535:
        raise ValueError("DATABASE_URL contains an invalid port.")
    query = parse_qs(parsed.query)
    sslmode = (query.get("sslmode") or ["default"])[0].lower()
    return {
        "scheme": parsed.scheme,
        "host": host,
        "port": port,
        "database": database,
        "sslmode": sslmode,
    }


def _network_failure(exc: BaseException, *, stage: str) -> dict:
    name = type(exc).__name__
    message = str(exc).lower()
    if isinstance(exc, socket.gaierror):
        return _failure("DNS_RESOLUTION_FAILED", "The database hostname could not be resolved.", exception_class=name)
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in message or "timeout" in message:
        category = "DNS_TIMEOUT" if stage == "dns" else "TCP_TIMEOUT"
        summary = "DNS lookup timed out." if stage == "dns" else "The database host did not accept a TCP connection before the timeout."
        return _failure(category, summary, exception_class=name)
    if isinstance(exc, ConnectionRefusedError) or "connection refused" in message:
        return _failure("TCP_CONNECTION_REFUSED", "The database host refused the TCP connection.", exception_class=name)
    if isinstance(exc, OSError) and getattr(exc, "errno", None) in {101, 113, 10051, 10065}:
        return _failure("NETWORK_UNREACHABLE", "The database host is unreachable from the API service network.", exception_class=name)
    return _failure(
        "DNS_LOOKUP_FAILED" if stage == "dns" else "TCP_CONNECTION_FAILED",
        "The database hostname or network connection check failed.",
        exception_class=name,
    )


def _postgres_failure(exc: BaseException) -> dict:
    name = type(exc).__name__
    message = str(exc).lower()
    sqlstate = getattr(exc, "sqlstate", None)
    if sqlstate is None:
        sqlstate = getattr(getattr(exc, "diag", None), "sqlstate", None)

    if sqlstate == "28P01" or (isinstance(sqlstate, str) and sqlstate.startswith("28")):
        return _failure("DATABASE_AUTHENTICATION_FAILED", "PostgreSQL rejected the configured username or password.", exception_class=name)
    if sqlstate == "3D000":
        return _failure("DATABASE_NOT_FOUND", "The configured PostgreSQL database name does not exist.", exception_class=name)
    if sqlstate == "42501":
        return _failure("DATABASE_PERMISSION_DENIED", "PostgreSQL authenticated the connection but denied the diagnostic query.", exception_class=name)
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timeout" in message or "timed out" in message:
        return _failure("DATABASE_CONNECTION_TIMEOUT", "PostgreSQL did not complete the connection before the timeout.", exception_class=name)
    if "ssl" in name.lower() or "tls" in name.lower() or "ssl" in message or "tls" in message:
        return _failure("TLS_HANDSHAKE_FAILED", "The TCP connection opened, but PostgreSQL TLS negotiation failed.", exception_class=name)
    if isinstance(sqlstate, str) and sqlstate.startswith("08"):
        return _failure("POSTGRES_CONNECTION_FAILED", "The PostgreSQL server closed or rejected the connection.", exception_class=name)
    return _failure("DATABASE_QUERY_FAILED", "The database connection or read-only test query failed.", exception_class=name)


def run_database_diagnostics() -> dict:
    """Run bounded, read-only checks against DATABASE_URL without leaking secrets."""
    checked_at = datetime.now(timezone.utc).isoformat()
    dsn = os.getenv("DATABASE_URL", "").strip()
    result = {
        "status": "failed",
        "checked_at": checked_at,
        "database_configured": bool(dsn),
        "configuration": None,
        "checks": {
            "dns": {"status": "NOT_RUN"},
            "tcp": {"status": "NOT_RUN"},
            "postgresql": {"status": "NOT_RUN"},
            "read_only_query": {"status": "NOT_RUN"},
        },
        "failure": None,
        "security": {
            "credentials_returned": False,
            "raw_exception_returned": False,
            "database_modified": False,
        },
    }
    if not dsn:
        result["failure"] = _failure("DATABASE_URL_NOT_CONFIGURED", "DATABASE_URL is not set in the API environment.")
        return result

    try:
        config = _configuration(dsn)
    except (TypeError, ValueError) as exc:
        result["failure"] = _failure("DATABASE_URL_INVALID", str(exc), exception_class=type(exc).__name__)
        return result
    result["configuration"] = config
    host, port = config["host"], config["port"]

    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses:
            raise socket.gaierror("No addresses returned.")
        result["checks"]["dns"] = {"status": "PASS", "address_count": len(addresses)}
    except Exception as exc:
        failure = _network_failure(exc, stage="dns")
        result["checks"]["dns"] = failure
        result["failure"] = failure
        return result

    try:
        connection = socket.create_connection((host, port), timeout=TCP_TIMEOUT_SECONDS)
        connection.close()
        result["checks"]["tcp"] = {"status": "PASS", "timeout_seconds": TCP_TIMEOUT_SECONDS}
    except Exception as exc:
        failure = _network_failure(exc, stage="tcp")
        result["checks"]["tcp"] = failure
        result["failure"] = failure
        return result

    try:
        with psycopg.connect(dsn, connect_timeout=DATABASE_TIMEOUT_SECONDS) as connection:
            result["checks"]["postgresql"] = {"status": "PASS"}
            row = connection.execute("SELECT 1").fetchone()
            if not row or row[0] != 1:
                raise RuntimeError("Read-only database check returned an unexpected result.")
            result["checks"]["read_only_query"] = {"status": "PASS", "query": "SELECT 1"}
    except Exception as exc:
        failure = _postgres_failure(exc)
        if result["checks"]["postgresql"]["status"] != "PASS":
            result["checks"]["postgresql"] = failure
        else:
            result["checks"]["read_only_query"] = failure
        result["failure"] = failure
        return result

    result["status"] = "ok"
    return result
