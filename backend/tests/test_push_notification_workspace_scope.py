from contextlib import contextmanager


def test_trade_notification_workspace_lookup_prefers_exact_setup_id(monkeypatch):
    import app.auth
    import app.demo_trading
    from app import push_notifications

    queried = []

    @contextmanager
    def workspace_scope(workspace_id):
        yield

    class FakeConnection:
        def __init__(self, workspace_id):
            self.workspace_id = workspace_id

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params):
            queried.append((self.workspace_id, sql, params))
            # Both workspaces contain the same market signal key, but only
            # workspace-a owns setup 501. An OR lookup would leak to b.
            if self.workspace_id == "workspace-a" and params == (501, 501):
                return FakeResult({"ok": 1})
            return FakeResult(None)

    class FakeResult:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    monkeypatch.setattr(app.auth, "list_workspace_ids", lambda: ["workspace-a", "workspace-b"])
    monkeypatch.setattr(app.demo_trading, "demo_workspace_scope", workspace_scope)
    monkeypatch.setattr(
        app.demo_trading,
        "_connect",
        lambda row_factory=None: FakeConnection(current_workspace[0]),
    )

    # The context manager sets the active workspace before _connect is used.
    current_workspace = ["workspace-a"]

    @contextmanager
    def tracked_scope(workspace_id):
        current_workspace[0] = workspace_id
        yield

    monkeypatch.setattr(app.demo_trading, "demo_workspace_scope", tracked_scope)

    matched = push_notifications._workspaces_with_demo_setup(
        501, "XAUUSD:15m:BUY:2026-12-11T14:00:00+00:00"
    )

    assert matched == ["workspace-a"]
    assert len(queried) == 2
    assert all("WHERE setup_id=%s" in sql for _, sql, _ in queried)
    assert all("signal_key" not in sql for _, sql, _ in queried)
    assert all(params == (501, 501) for _, _, params in queried)


def test_trade_notification_workspace_lookup_uses_signal_key_only_for_legacy_event(monkeypatch):
    import app.auth
    import app.demo_trading
    from app import push_notifications

    queried = []

    @contextmanager
    def tracked_scope(workspace_id):
        current_workspace[0] = workspace_id
        yield

    class FakeResult:
        def fetchone(self):
            return {"ok": 1}

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, sql, params):
            queried.append((sql, params))
            return FakeResult()

    current_workspace = [""]

    monkeypatch.setattr(app.auth, "list_workspace_ids", lambda: ["workspace-legacy"])
    monkeypatch.setattr(app.demo_trading, "demo_workspace_scope", tracked_scope)
    monkeypatch.setattr(app.demo_trading, "_connect", lambda row_factory=None: FakeConnection())

    key = "EURUSD:1h:SELL:2026-12-11T13:00:00+00:00"
    assert push_notifications._workspaces_with_demo_setup(None, key) == ["workspace-legacy"]
    assert len(queried) == 1
    sql, params = queried[0]
    assert "WHERE signal_key=%s" in sql
    assert "setup_id" not in sql
    assert params == (key, key)


def test_trade_notification_workspace_lookup_rejects_event_without_identity(monkeypatch):
    import app.auth
    from app import push_notifications

    monkeypatch.setattr(
        app.auth,
        "list_workspace_ids",
        lambda: (_ for _ in ()).throw(AssertionError("No workspace scan expected")),
    )
    assert push_notifications._workspaces_with_demo_setup(None, "") == []
