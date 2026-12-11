from pathlib import Path


ROOT = Path(__file__).parents[1]


def _source(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_demo_ledger_migrates_old_device_accounts_without_merging_them():
    code = _source("app/demo_trading.py")
    assert "SET workspace_id='legacy-device-' || device_id" in code
    assert "DROP POLICY IF EXISTS tradesight_schema_migration_access" in code
    assert "CREATE POLICY tradesight_schema_migration_access" in code
    assert "DROP POLICY IF EXISTS tradesight_workspace_isolation" in code
    assert "PRIMARY KEY (workspace_id,id)" in code
    assert "goldsight_demo_trades_workspace_signal_uq" in code
    migration = code[code.index("# Retire the previous per-installation tenant guard"):code.index("# Do not seed an anonymous legacy account here.")]
    assert migration.index("ALTER TABLE goldsight_demo_account DROP CONSTRAINT") < migration.index("ALTER TABLE {table} ALTER COLUMN device_id DROP NOT NULL")


def test_setup_execution_state_is_stored_outside_shared_market_history():
    code = _source("app/demo_trading.py")
    assert "CREATE TABLE IF NOT EXISTS tradesight_workspace_setup_execution" in code
    assert "PRIMARY KEY (workspace_id, setup_id)" in code
    assert "CREATE POLICY tradesight_workspace_setup_execution_isolation" in code
    process = code[code.index("def process_demo_market("):code.index("\ndef process_demo_market_batch(")]
    manual = code[code.index("def take_demo_setup("):code.index("\ndef close_demo_trade(")]
    assert "save_workspace_setup_execution(" in process
    assert "save_workspace_setup_execution(" in manual
    assert "UPDATE goldsight_setup_history" not in process
    assert "UPDATE goldsight_setup_history" not in manual


def test_notification_history_and_push_test_require_workspace_ownership():
    code = _source("app/main.py")
    for route in (
        '@app.get("/api/v1/notifications")',
        '@app.post("/api/v1/push/subscribe")',
        '@app.post("/api/v1/push/test")',
        '@app.delete("/api/v1/push/subscribe")',
        '@app.post("/api/v1/push/fcm/register")',
        '@app.post("/api/v1/push/fcm/test")',
    ):
        start = code.index(route)
        end = code.find("\n\n@app.", start + len(route))
        block = code[start:end if end >= 0 else len(code)]
        assert "_require_workspace_demo_scope(" in block, route


def test_setup_and_trade_outcome_alerts_are_device_local_not_server_broadcasts():
    import_source = _source("app/push_notifications.py")
    fcm = _source("app/fcm_notifications.py")

    setup = import_source[
        import_source.index("def _send_setup_notification_once"):
        import_source.index("\\ndef send_setup_notification")
    ]
    trade = import_source[
        import_source.index("def _send_trade_outcome_notification_once"):
        import_source.index("\\ndef send_trade_outcome_notification")
    ]

    for sender in (setup, trade):
        assert "_mark_notification_device_local_only" in sender
        assert "send_to_devices" not in sender
        assert "webpush(" not in sender

    assert "remote_delivery_disabled_at" in import_source
    retry = import_source[
        import_source.index("def retry_pending_trade_outcome_notifications"):
        import_source.index("\\ndef is_news_notification_eligible")
    ]
    assert "remote_delivery_disabled_at IS NULL" in retry

    # Other native notification categories retain their registered-device path.
    assert "def send_news_to_devices(" in fcm
    assert "def send_to_devices(" in fcm
    assert "workspace_id: str | None = None" in fcm
    assert "WHERE workspace_id=%s" in fcm
    assert "workspace_id = EXCLUDED.workspace_id" in fcm


def test_workspace_push_registration_persists_workspace_owner():
    push = _source("app/push_notifications.py")
    fcm = _source("app/fcm_notifications.py")
    assert "def save_subscription(subscription: dict[str, Any], workspace_id: str | None = None)" in push
    assert "workspace_id = EXCLUDED.workspace_id" in push
    assert "def register_device(payload: dict[str, Any], workspace_id: str | None = None)" in fcm
    assert "workspace_id TEXT" in fcm
