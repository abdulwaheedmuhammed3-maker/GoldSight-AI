from app.demo_trading import RISK_FRACTION, MAX_OPEN_TRADES, STARTING_BALANCE


def test_demo_account_uses_conservative_one_percent_risk() -> None:
    assert RISK_FRACTION == 0.01
    assert MAX_OPEN_TRADES == 3


def test_demo_account_uses_nigerian_retail_starting_balance() -> None:
    assert STARTING_BALANCE == 300_000.0


def test_legacy_balance_migration_ignores_reset_only_trade_history() -> None:
    # RESET rows are audit history, not active/settled trades; they should
    # not block the one-time upgrade from the old ₦100,000 account.
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    migration_start = code.index("# Upgrade a legacy")
    migration_end = code.index("        conn.commit()", migration_start)
    migration = code[migration_start:migration_end]
    assert "WHERE status IN ('OPEN','CLOSED')" in migration
    assert "NOT EXISTS" in migration
    assert "AND starting_balance=100000" in migration


def test_demo_margin_guard_preserves_half_of_equity() -> None:
    from app.demo_trading import _has_margin_capacity

    assert _has_margin_capacity(300000, 90000, 60000)
    assert not _has_margin_capacity(300000, 90000, 60001)
    assert not _has_margin_capacity(300000, 150000, 1)
    assert not _has_margin_capacity(300000, -1, 1)
    assert not _has_margin_capacity(0, 0, 0)


def test_demo_signal_must_match_exact_latest_completed_candle() -> None:
    from app.demo_trading import _signal_matches_latest_bar

    assert _signal_matches_latest_bar("2026-10-30T16:15:00+00:00", 1793376900) is True
    assert _signal_matches_latest_bar("2026-10-30T16:00:00+00:00", 1793376900) is False
    assert _signal_matches_latest_bar("not-a-timestamp", 1793376900) is False
    assert _signal_matches_latest_bar(None, 1793376900) is False


def test_demo_trade_levels_must_be_finite_and_directionally_valid() -> None:
    from app.demo_trading import _valid_trade_levels

    assert _valid_trade_levels("BUY", 100, 95, 110)
    assert _valid_trade_levels("SELL", 100, 105, 90)
    assert not _valid_trade_levels("BUY", 100, 105, 110)
    assert not _valid_trade_levels("SELL", 100, 95, 90)
    assert not _valid_trade_levels("BUY", 100, 95, 95)
    assert not _valid_trade_levels("BUY", float("nan"), 95, 110)


def test_demo_account_uses_fixed_user_selected_volume_per_instrument() -> None:
    from app.demo_trading import DEMO_FIXED_LOTS

    assert DEMO_FIXED_LOTS == {
        "XAUUSD": 0.01,
        "BTCUSD": 0.03,
        "EURUSD": 0.08,
        "GBPUSD": 0.08,
        "USDJPY": 0.08,
        "AUDUSD": 0.08,
        "USDCAD": 0.08,
        "USDCHF": 0.08,
        "NZDUSD": 0.08,
        "EURGBP": 0.08,
    }


def test_demo_margin_guard_rejects_boolean_inputs() -> None:
    from app.demo_trading import _has_margin_capacity

    assert not _has_margin_capacity(True, 0, 0)
    assert not _has_margin_capacity(300000, False, 1)
    assert not _has_margin_capacity(300000, 0, True)



def test_account_row_lock_is_opt_in_and_uses_for_update() -> None:
    from app.demo_trading import _account

    class FakeResult:
        def fetchone(self):
            return {"id": 1, "balance": 300000.0}

    class FakeConnection:
        def __init__(self):
            self.queries = []

        def execute(self, query):
            self.queries.append(query)
            return FakeResult()

    conn = FakeConnection()
    _account(conn)
    assert "FOR UPDATE" not in conn.queries[-1]
    _account(conn, for_update=True)
    assert conn.queries[-1].endswith("FOR UPDATE")



def test_global_demo_reset_deletes_trades_and_signal_history_before_balance_reset() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    reset = code[code.index("def reset_demo_account()") :]
    lock = reset.index("SELECT id FROM goldsight_demo_account WHERE id=1 FOR UPDATE")
    history_lock = reset.index("LOCK TABLE goldsight_setup_history IN ACCESS EXCLUSIVE MODE")
    trade_delete = reset.index("DELETE FROM goldsight_demo_trades")
    history_delete = reset.index("DELETE FROM goldsight_setup_history")
    balance_update = reset.index("UPDATE goldsight_demo_account SET balance=")
    assert lock < history_lock < trade_delete < history_delete < balance_update
    assert "status='RESET'" not in reset
    assert "auto_trade=TRUE" in reset


def test_demo_sizing_preview_reports_fixed_lot_risk_rejection(monkeypatch) -> None:
    from app.demo_trading import demo_sizing_preview

    monkeypatch.setattr("app.demo_trading._quote_to_ngn_demo_rate", lambda symbol: (1344.0, "BROKER_CONFIGURED"))
    result = demo_sizing_preview(
        symbol="EURUSD", side="BUY", entry=1.12195, stop_loss=1.12087225,
        balance=305901.77, used_margin=0.0,
    )
    assert result["status"] == "REJECTED"
    assert result["configured_lot"] == 0.08
    assert result["quote_to_ngn_rate"] == 1344.0
    assert result["quote_to_ngn_rate_source"] == "BROKER_CONFIGURED"
    assert result["risk_budget_ngn"] == 3059.02
    assert result["risk_budget_ok"] is False
    assert "1% budget" in result["reason"]
    assert "Estimated margin exceeds the 50% utilization cap." not in result["reason"]
    assert result["estimated_margin_ngn"] is None


def test_demo_sizing_preview_passes_when_fixed_volume_within_risk_and_margin(monkeypatch) -> None:
    from app.demo_trading import demo_sizing_preview

    monkeypatch.setattr("app.demo_trading._quote_to_ngn_demo_rate", lambda symbol: (1344.0, "BROKER_CONFIGURED"))
    result = demo_sizing_preview(
        symbol="EURUSD", side="BUY", entry=1.12, stop_loss=1.1199,
        balance=305901.77, used_margin=0.0,
    )
    assert result["status"] == "PASS"
    assert result["configured_lot"] == 0.08
    assert result["recommended_lot"] == 0.08
    assert result["risk_budget_ok"] is True
    assert result["margin_capacity_ok"] is True


def test_demo_sizing_preview_rejects_wrong_stop_direction(monkeypatch) -> None:
    from app.demo_trading import demo_sizing_preview

    monkeypatch.setattr("app.demo_trading._quote_to_ngn_demo_rate", lambda symbol: (1344.0, "BROKER_CONFIGURED"))
    try:
        demo_sizing_preview(
            symbol="EURUSD", side="BUY", entry=1.12, stop_loss=1.121,
            balance=305901.77,
        )
    except ValueError as exc:
        assert "Stop-loss must be below entry" in str(exc)
    else:
        raise AssertionError("Invalid BUY stop-loss direction must be rejected.")



def test_demo_signal_key_uses_canonical_utc_timestamp() -> None:
    from app.demo_trading import _demo_signal_key

    zulu = _demo_signal_key("XAUUSD", "5m", "BUY", "2026-11-12T20:30:00Z")
    offset = _demo_signal_key("XAUUSD", "5m", "BUY", "2026-11-12T21:30:00+01:00")

    assert zulu == offset
    assert zulu.endswith("2026-11-12T20:30:00+00:00")


def test_demo_entry_requires_exact_persisted_setup_levels() -> None:
    from app.demo_trading import _saved_setup_matches

    class FakeResult:
        def fetchone(self):
            return {"entry": 100.0, "stop_loss": 95.0, "take_profits": [110.0, 115.0]}

    class FakeConnection:
        def __init__(self):
            self.query = ""
            self.params = None

        def execute(self, query, params):
            self.query, self.params = query, params
            return FakeResult()

    conn = FakeConnection()
    assert _saved_setup_matches(conn, "key", "XAUUSD", "5m", "BUY", 100, 95, 110)
    assert not _saved_setup_matches(conn, "key", "XAUUSD", "5m", "BUY", 101, 95, 110)
    assert "goldsight_setup_history" in conn.query
    assert conn.params == ("key", "XAUUSD", "5m", "BUY")


def test_demo_entry_uses_persisted_setup_levels_and_signal_identity() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    process = code[code.index("def process_demo_market("):code.index("\ndef set_demo_automation(")]
    assert 'market_data.get("signal")' in process
    assert "FROM goldsight_setup_history" in process
    assert "_demo_signal_key" in process
    assert 'setup["id"]' in process
    assert 'setup["entry"]' in process
    assert "INSERT INTO goldsight_demo_pending_orders" in process
    assert "ON CONFLICT (signal_key) DO NOTHING" in process


def test_demo_entry_queue_has_only_the_three_open_trade_capacity_gate() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    queue = code[code.index("def _drain_demo_setup_queue("):code.index("\ndef process_demo_market(")]
    assert "WHERE p.status='PENDING'" in queue
    assert "MAX_OPEN_TRADES" in queue
    assert "get_tracked_quote" not in queue
    assert "calculate_position_size" not in queue
    assert "risk_ok" not in queue
    assert "margin_ok" not in queue
    assert "signal_fresh" not in queue


def test_setup_history_persists_setup_identity_into_notification_payload() -> None:
    from pathlib import Path

    root = Path(__file__).parents[1] / "app"
    history = (root / "setup_history.py").read_text(encoding="utf-8")
    notifications = (root / "push_notifications.py").read_text(encoding="utf-8")
    assert "inserted_setup_id = int(inserted_row[0])" in history
    assert 'notification_signal["setup_id"] = inserted_setup_id' in history
    assert 'notification_signal["signal_key"] = key' in history
    assert '"setup_id": signal.get("setup_id")' in notifications
    assert '"signal_key": signal.get("signal_key")' in notifications


def test_demo_staged_tp_management_requires_strong_three_target_setup():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "bool(len(targets) >= 3)" in code
    assert "staged_management" in code
    assert "tp1_done" in code and "tp2_done" in code
    assert "original_lot * 0.50" in code
    assert "original_lot * 0.25" in code
    assert 'float(trade["entry"]) if tp1_done' in code
    assert "SL wins ties" in code


def test_demo_staged_tp_columns_are_added_safely_for_existing_accounts():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS tp1_done" in code
    assert "ADD COLUMN IF NOT EXISTS tp2_done" in code
    assert "ADD COLUMN IF NOT EXISTS partial_pnl" in code
    assert "ADD COLUMN IF NOT EXISTS staged_management" in code



def test_legacy_demo_trades_without_lot_size_keep_risk_based_pnl_fallback():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert 'original_lot = float(trade.get("lot_size") or 1.0)' in code
    assert 'if trade.get("lot_size") and trade.get("contract_size")' in code


def test_open_staged_trade_partial_profit_is_in_realized_account_pnl():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    totals = code[code.index("totals = conn.execute"):code.index('realized = float(totals["realized_pnl"]')]
    assert "SUM(pnl) FILTER (WHERE status='CLOSED')" in totals
    assert "SUM(partial_pnl) FILTER (WHERE status='OPEN')" in totals


def test_demo_order_type_uses_executable_quote_for_all_four_pending_types():
    from app.demo_trading import classify_demo_order_type
    assert classify_demo_order_type('BUY', 99, 100) == 'BUY LIMIT'
    assert classify_demo_order_type('BUY', 101, 100) == 'BUY STOP'
    assert classify_demo_order_type('SELL', 101, 100) == 'SELL LIMIT'
    assert classify_demo_order_type('SELL', 99, 100) == 'SELL STOP'
    assert classify_demo_order_type('BUY', 100, 100) == 'BUY MARKET'
    assert classify_demo_order_type('SELL', 100, 100) == 'SELL MARKET'


def test_pending_demo_order_waits_for_correct_live_entry_side():
    from app.demo_trading import pending_order_triggered
    assert not pending_order_triggered('BUY LIMIT', 100, 100.1, 100.2)
    assert pending_order_triggered('BUY LIMIT', 100, 99.8, 99.9)
    assert not pending_order_triggered('BUY STOP', 100, 99.8, 99.9)
    assert pending_order_triggered('BUY STOP', 100, 100.1, 100.2)
    assert not pending_order_triggered('SELL LIMIT', 100, 99.8, 99.9)
    assert pending_order_triggered('SELL LIMIT', 100, 100.1, 100.2)
    assert not pending_order_triggered('SELL STOP', 100, 100.1, 100.2)
    assert pending_order_triggered('SELL STOP', 100, 99.8, 99.9)
    assert not pending_order_triggered('BUY LIMIT', 100, 101, 100)


def test_demo_uses_fallback_lot_for_any_detected_symbol() -> None:
    from app.demo_trading import _demo_lot_size

    assert _demo_lot_size("XAUUSD") == 0.01
    assert _demo_lot_size("BTCUSD") == 0.03
    assert _demo_lot_size("XPDUSD") == 0.01
    assert _demo_lot_size("USDNGN") == 0.01


def test_demo_auto_execution_is_always_enabled_and_not_quote_gated() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    process = code[code.index("def process_demo_market("):code.index("\ndef set_demo_automation(")]
    assert "get_tracked_quote" not in process
    assert 'account["auto_trade"]' not in process
    assert "MAX_OPEN_TRADES" in process
    assert "signal_fresh" not in process
    assert "allow_new_entries and" not in process


def test_demo_setup_queue_opens_at_saved_entry_without_margin_or_quote_gate() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    queue = code[code.index("def _drain_demo_setup_queue("):code.index("\ndef process_demo_market(")]
    assert 'float(queued["entry"])' in queue
    assert "estimated_margin" in queue
    assert "ON CONFLICT (signal_key) DO NOTHING" in queue
    assert "get_tracked_quote" not in queue
    assert "calculate_position_size" not in queue
    assert "risk_ok" not in queue
    assert "margin_ok" not in queue


def test_demo_batch_reuses_one_database_connection_in_recorder_order(monkeypatch) -> None:
    from app.demo_trading import process_demo_market_batch

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

    connection = FakeConnection()
    calls = []

    monkeypatch.setattr("app.demo_trading.database_configured", lambda: True)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost/test")
    monkeypatch.setattr("app.demo_trading.psycopg.connect", lambda *args, **kwargs: connection)

    queue_states = []

    def fake_process(symbol, timeframe, market_data, allow_new_entries=True, _connection=None, _queue_state=None):
        calls.append((symbol, _connection))
        queue_states.append(_queue_state)
        market_data["demo_entry_diagnostics"] = {
            "status": "NO_NEW_SETUP",
            "reason": "No persisted setup for this test.",
        }

    monkeypatch.setattr("app.demo_trading.process_demo_market", fake_process)
    items = [
        ("XAUUSD", "5m", {}, True),
        ("BTCUSD", "5m", {}, True),
        ("EURUSD", "5m", {}, True),
    ]

    metrics = process_demo_market_batch(items)

    assert [symbol for symbol, _ in calls] == ["XAUUSD", "BTCUSD", "EURUSD"]
    assert all(shared is connection for _, shared in calls)
    assert all(state is queue_states[0] for state in queue_states)
    assert queue_states[0] == {"drained": False, "remaining": 0}
    assert len(metrics["item_durations_seconds"]) == 3
    assert metrics["duration_seconds"] >= 0


def test_demo_batch_keeps_existing_global_open_trade_limit() -> None:
    from app.demo_trading import MAX_OPEN_TRADES

    assert MAX_OPEN_TRADES == 3



def test_demo_position_management_fast_path_skips_legacy_entry_queries(monkeypatch):
    from datetime import datetime, timezone
    from app.demo_trading import _manage_demo_market

    class FakeCursor:
        def fetchall(self):
            return []

        def fetchone(self):
            return None

    class FakeConnection:
        def __init__(self):
            self.queries = []

        def execute(self, query, params=None):
            self.queries.append(query)
            return FakeCursor()

    connection = FakeConnection()
    monkeypatch.setattr("app.demo_trading.database_configured", lambda: True)
    monkeypatch.setattr(
        "app.demo_trading._account",
        lambda *args, **kwargs: pytest.fail("no-entry management must not re-read/lock the account"),
    )
    candle_time = int(datetime.now(timezone.utc).timestamp()) - 600
    market_data = {
        "status": "LIVE",
        "candles": [{
            "time": candle_time, "open": 100, "high": 101,
            "low": 99, "close": 100, "closed": True,
        }],
    }

    changed = _manage_demo_market(
        "EURUSD", "5m", market_data, allow_new_entries=False, connection=connection
    )

    assert changed is False
    assert len(connection.queries) == 1
    assert "SELECT * FROM goldsight_demo_trades WHERE status='OPEN'" in connection.queries[0]

def test_server_demo_mark_uses_shared_executable_quote_for_buy_and_sell() -> None:
    from app.demo_trading import _demo_mark_for_trade

    buy = {
        "side": "BUY", "entry": 2000.0, "stop_loss": 1990.0,
        "risk_amount": 3000.0, "staged_management": False,
    }
    sell = {
        "side": "SELL", "entry": 2000.0, "stop_loss": 2010.0,
        "risk_amount": 3000.0, "staged_management": False,
    }
    quote = {
        "status": "LIVE", "bid": 2010.0, "ask": 2011.0,
        "updated_at": "2026-12-02T01:00:00+00:00", "provider": "Test feed",
    }

    buy_mark = _demo_mark_for_trade(buy, quote)
    sell_mark = _demo_mark_for_trade(sell, {**quote, "bid": 1989.0, "ask": 1990.0})

    assert buy_mark["mark_status"] == "LIVE"
    assert buy_mark["mark_price"] == 2010.0
    assert buy_mark["mark_pnl"] == 3000.0
    assert sell_mark["mark_price"] == 1990.0
    assert sell_mark["mark_pnl"] == 3000.0


def test_server_demo_mark_retains_stale_quote_and_corrects_breakeven_stop() -> None:
    from app.demo_trading import _demo_mark_for_trade

    trade = {
        "side": "BUY", "entry": 100.0, "stop_loss": 100.0,
        "risk_amount": 3000.0, "staged_management": True,
        "tp1_done": True, "tp2_done": False,
        "target_levels": "[105, 110, 115]",
    }
    quote = {
        "status": "OFFLINE", "bid": 108.0, "ask": 108.1,
        "updated_at": "2026-12-02T00:58:00+00:00",
        "quote_age_seconds": 120, "provider": "Test feed",
    }

    mark = _demo_mark_for_trade(trade, quote)

    assert mark["mark_status"] == "STALE"
    assert mark["mark_price"] == 108.0
    assert mark["mark_pnl"] == 2400.0
    assert "Last known" in mark["mark_reason"]



def test_server_demo_mark_uses_saved_original_stop_after_breakeven_move() -> None:
    from app.demo_trading import _demo_mark_for_trade

    trade = {
        "side": "BUY", "entry": 100.0, "stop_loss": 100.0,
        "initial_stop_loss": 96.0, "risk_amount": 1000.0,
        "staged_management": True, "tp1_done": True, "tp2_done": False,
        "target_levels": "[105, 110, 115]",
    }
    quote = {
        "status": "LIVE", "bid": 108.0, "ask": 108.1,
        "updated_at": "2026-12-02T01:00:00+00:00", "provider": "Test feed",
    }

    mark = _demo_mark_for_trade(trade, quote)

    assert mark["mark_pnl"] == 1000.0

def test_server_demo_mark_rejects_missing_executable_quote() -> None:
    from app.demo_trading import _demo_mark_for_trade

    mark = _demo_mark_for_trade(
        {"side": "BUY", "entry": 100.0, "stop_loss": 95.0, "risk_amount": 1000.0},
        {"status": "OFFLINE", "price": 102.0, "bid": None, "ask": None},
    )

    assert mark["mark_status"] == "UNAVAILABLE"
    assert mark["mark_pnl"] is None

