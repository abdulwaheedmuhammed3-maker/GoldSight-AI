import socket

import app.database_diagnostics as diagnostics


DSN = "postgresql://trade_user:do-not-return-this-password@db.example.test:23176/defaultdb?sslmode=require"


def _pass_dns_and_tcp(monkeypatch):
    monkeypatch.setattr(
        diagnostics.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 23176))],
    )

    class FakeSocket:
        def close(self):
            pass

    monkeypatch.setattr(
        diagnostics.socket,
        "create_connection",
        lambda *args, **kwargs: FakeSocket(),
    )


def test_reports_missing_database_url_without_connection_attempts(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    result = diagnostics.run_database_diagnostics()

    assert result["failure"]["category"] == "DATABASE_URL_NOT_CONFIGURED"
    assert result["database_configured"] is False
    assert result["checks"]["dns"]["status"] == "NOT_RUN"


def test_invalid_database_url_is_reported_without_returning_dsn(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "not-a-postgres-uri-with-private-value")

    result = diagnostics.run_database_diagnostics()

    assert result["failure"]["category"] == "DATABASE_URL_INVALID"
    assert "private-value" not in str(result)


def test_dns_failure_is_classified_and_credentials_are_never_returned(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)

    def fail_dns(*args, **kwargs):
        raise socket.gaierror("private resolver detail")

    monkeypatch.setattr(diagnostics.socket, "getaddrinfo", fail_dns)

    result = diagnostics.run_database_diagnostics()

    assert result["failure"]["category"] == "DNS_RESOLUTION_FAILED"
    assert result["checks"]["dns"]["status"] == "FAIL"
    assert result["configuration"] == {
        "scheme": "postgresql",
        "host": "db.example.test",
        "port": 23176,
        "database": "defaultdb",
        "sslmode": "require",
    }
    assert "do-not-return-this-password" not in str(result)
    assert "private resolver detail" not in str(result)


def test_tcp_timeout_is_distinguished_from_dns_failure(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)
    monkeypatch.setattr(
        diagnostics.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.10", 23176))],
    )

    def fail_tcp(*args, **kwargs):
        raise socket.timeout("private timeout details")

    monkeypatch.setattr(diagnostics.socket, "create_connection", fail_tcp)

    result = diagnostics.run_database_diagnostics()

    assert result["checks"]["dns"]["status"] == "PASS"
    assert result["failure"]["category"] == "TCP_TIMEOUT"
    assert result["checks"]["postgresql"]["status"] == "NOT_RUN"
    assert "private timeout details" not in str(result)


def test_postgres_authentication_error_is_classified_without_raw_message(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)
    _pass_dns_and_tcp(monkeypatch)

    class FakeAuthenticationError(Exception):
        sqlstate = "28P01"

    def fail_connect(*args, **kwargs):
        raise FakeAuthenticationError("password do-not-return-this-password rejected")

    monkeypatch.setattr(diagnostics.psycopg, "connect", fail_connect)

    result = diagnostics.run_database_diagnostics()

    assert result["checks"]["dns"]["status"] == "PASS"
    assert result["checks"]["tcp"]["status"] == "PASS"
    assert result["failure"]["category"] == "DATABASE_AUTHENTICATION_FAILED"
    assert "do-not-return-this-password" not in str(result)
    assert "password" not in str(result).lower()


def test_successful_connection_runs_only_read_only_select(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DSN)
    _pass_dns_and_tcp(monkeypatch)
    executed = []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql):
            executed.append(sql)
            return self

        def fetchone(self):
            return (1,)

    monkeypatch.setattr(
        diagnostics.psycopg,
        "connect",
        lambda *args, **kwargs: FakeConnection(),
    )

    result = diagnostics.run_database_diagnostics()

    assert result["status"] == "ok"
    assert all(result["checks"][name]["status"] == "PASS" for name in (
        "dns", "tcp", "postgresql", "read_only_query"
    ))
    assert executed == ["SELECT 1"]
    assert result["security"] == {
        "credentials_returned": False,
        "raw_exception_returned": False,
        "database_modified": False,
    }
