from app.demo_trading import RISK_FRACTION, MAX_OPEN_TRADES, STARTING_BALANCE


def test_demo_account_uses_conservative_one_percent_risk() -> None:
    assert RISK_FRACTION == 0.01
    assert MAX_OPEN_TRADES == 3


def test_demo_open_trade_limit_is_configurable_from_one_to_three() -> None:
    from app.demo_trading import validate_demo_max_open_trades, _demo_open_trade_limit

    assert validate_demo_max_open_trades(1) == 1
    assert validate_demo_max_open_trades(2) == 2
    assert validate_demo_max_open_trades(3) == 3
    assert _demo_open_trade_limit({"max_open_trades": 2}) == 2
    assert _demo_open_trade_limit({}) == 3
    for invalid in (0, 4, 1.5, float("nan"), float("inf"), True, "bad"):
        try:
            validate_demo_max_open_trades(invalid)
        except ValueError:
            continue
        raise AssertionError(f"Invalid open-trade limit should be rejected: {invalid!r}")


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


def test_demo_account_uses_user_selected_fixed_volumes_and_dynamic_other_forex() -> None:
    from app.demo_trading import DEMO_FIXED_LOTS, DEMO_DYNAMIC_SYMBOLS

    assert DEMO_FIXED_LOTS == {
        "XAUUSD": 0.01,
        "BTCUSD": 0.03,
        "EURUSD": 0.08,
        "GBPUSD": 0.08,
    }
    assert set(DEMO_DYNAMIC_SYMBOLS) == {
        "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "NZDUSD", "EURGBP",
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
    assert "auto_trade=FALSE" in reset



def test_v1_auth_rollout_preserves_existing_demo_and_setup_history() -> None:
    from pathlib import Path

    root = Path(__file__).parents[1]
    source = (root / "app" / "demo_trading.py").read_text(encoding="utf-8")
    migration = source[
        source.index("def initialize_clean_v1_demo_history()"):
        source.index("def reset_demo_account()")
    ]
    assert "preserved" in migration
    assert "DELETE FROM goldsight_demo_trades" not in migration
    assert "DELETE FROM goldsight_setup_history" not in migration
    assert "SET balance=%s, starting_balance=%s, auto_trade=FALSE" not in migration

    startup = (root / "app" / "main.py").read_text(encoding="utf-8")
    assert 'run_stage("v1_clean_demo_history"' not in startup


def test_v1_client_does_not_clear_history_or_demo_account_caches() -> None:
    from pathlib import Path

    frontend = Path(__file__).parents[2] / "frontend"
    helper = (frontend / "src" / "demoApi.ts").read_text(encoding="utf-8")
    entrypoint = (frontend / "src" / "main.tsx").read_text(encoding="utf-8")

    assert "localStorage.removeItem(" not in helper
    assert "initializeV1CleanHistoryClientCaches()" not in entrypoint



def test_fixed_eurusd_volume_is_rejected_when_it_exceeds_one_percent_risk(monkeypatch) -> None:
    from app.demo_trading import demo_sizing_preview

    monkeypatch.setattr("app.demo_trading._quote_to_ngn_demo_rate", lambda symbol: (1344.0, "BROKER_CONFIGURED"))
    result = demo_sizing_preview(
        symbol="EURUSD", side="BUY", entry=1.12195, stop_loss=1.12087225,
        balance=305901.77, used_margin=0.0, risk_pct=1.0,
    )
    assert result["status"] == "REJECTED"
    assert result["configured_lot"] == 0.08
    assert result["lot_sizing_mode"] == "FIXED"
    assert result["recommended_lot"] == 0.0
    assert result["risk_budget_ngn"] == 3059.02
    assert result["estimated_loss_ngn"] > result["risk_budget_ngn"]
    assert result["risk_budget_ok"] is False


def test_fixed_eurusd_volume_is_rejected_when_it_exceeds_selected_two_percent_risk(monkeypatch) -> None:
    from app.demo_trading import demo_sizing_preview

    monkeypatch.setattr("app.demo_trading._quote_to_ngn_demo_rate", lambda symbol: (1344.0, "BROKER_CONFIGURED"))
    result = demo_sizing_preview(
        symbol="EURUSD", side="BUY", entry=1.12, stop_loss=1.119,
        balance=305901.77, used_margin=0.0, risk_pct=2.0,
    )
    assert result["status"] == "REJECTED"
    assert result["risk_per_trade_pct"] == 2.0
    assert result["configured_lot"] == 0.08
    assert result["lot_sizing_mode"] == "FIXED"
    assert result["recommended_lot"] == 0.0
    assert result["risk_budget_ngn"] == 6118.04
    assert result["estimated_loss_ngn"] > result["risk_budget_ngn"]
    assert result["risk_budget_ok"] is False


def test_fixed_eurusd_volume_passes_when_stop_distance_fits_selected_risk(monkeypatch) -> None:
    from app.demo_trading import demo_sizing_preview

    monkeypatch.setattr("app.demo_trading._quote_to_ngn_demo_rate", lambda symbol: (1344.0, "BROKER_CONFIGURED"))
    result = demo_sizing_preview(
        symbol="EURUSD", side="BUY", entry=1.12, stop_loss=1.11999,
        balance=305901.77, used_margin=0.0, risk_pct=1.0,
    )
    assert result["status"] == "PASS"
    assert result["configured_lot"] == 0.08
    assert result["lot_sizing_mode"] == "FIXED"
    assert result["recommended_lot"] == 0.08
    assert result["risk_budget_ngn"] == 3059.02
    assert result["estimated_loss_ngn"] <= result["risk_budget_ngn"]
    assert result["risk_budget_ok"] is True


def test_demo_fixed_xau_and_btc_lots_are_never_resized(monkeypatch) -> None:
    from app.demo_trading import demo_sizing_preview

    monkeypatch.setattr("app.demo_trading._quote_to_ngn_demo_rate", lambda symbol: (1344.0, "BROKER_CONFIGURED"))
    xau = demo_sizing_preview(
        symbol="XAUUSD", side="BUY", entry=4200, stop_loss=4190,
        balance=300000, risk_pct=5.0,
    )
    btc = demo_sizing_preview(
        symbol="BTCUSD", side="BUY", entry=65000, stop_loss=64900,
        balance=300000, risk_pct=5.0,
    )
    assert xau["configured_lot"] == xau["recommended_lot"] == 0.01
    assert btc["configured_lot"] == btc["recommended_lot"] == 0.03
    assert xau["lot_sizing_mode"] == btc["lot_sizing_mode"] == "FIXED"


def test_demo_risk_setting_is_validated_between_quarter_and_five_percent() -> None:
    from app.demo_trading import validate_demo_risk_pct

    assert validate_demo_risk_pct(0.25) == 0.25
    assert validate_demo_risk_pct(1) == 1.0
    assert validate_demo_risk_pct(5) == 5.0
    for invalid in (0, 0.1, 5.01, float("nan"), float("inf"), True, "bad"):
        try:
            validate_demo_risk_pct(invalid)
        except ValueError:
            continue
        raise AssertionError(f"Invalid demo risk should be rejected: {invalid!r}")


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
    assert "ON CONFLICT (workspace_id,signal_key) DO NOTHING" in process
    # Auto Trade OFF and automatic rejection decisions are stored in the active
    # workspace overlay, not written onto shared market-signal history.
    assert "MANUAL_APPROVAL_REQUIRED" in process
    assert "save_workspace_setup_execution(" in process
    assert "UPDATE goldsight_setup_history" not in process


def test_demo_entry_queue_enforces_expiry_risk_margin_and_position_limits() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    queue = code[code.index("def _drain_demo_setup_queue("):code.index("\ndef process_demo_market(")]
    assert "WHERE p.status='PENDING'" in queue
    assert "_demo_open_trade_limit(account)" in queue
    assert "same_symbol_open" in queue
    assert "timeframe_seconds" in queue and 'pending_status="EXPIRED"' in queue
    assert "demo_sizing_preview(" in queue
    assert 'if sizing.get("status") != "PASS"' in queue
    assert "estimated_margin" in queue
    # The auto queue must verify a fresh same-provider executable quote before entry.
    assert 'float(queued["entry"])' in queue
    assert "_validate_demo_entry_quote(" in queue
    assert "get_tracked_quote" in queue
    assert "execution_entry" in queue
    assert "_open_demo_risk_exposure(conn)" in queue




def test_setup_history_send_and_entry_trigger_events_are_separate():
    from pathlib import Path

    root = Path(__file__).parents[1] / "app"
    history = (root / "setup_history.py").read_text(encoding="utf-8")
    notifications = (root / "push_notifications.py").read_text(encoding="utf-8")

    # Saving a validated setup creates one SETUP_SENT outbox event, separate
    # from the live entry-trigger event.
    record_function = history[
        history.index("def _record_setup_persisted"):
        history.index("\ndef record_setup", history.index("def _record_setup_persisted"))
    ]
    assert "RETURNING id" in record_function
    assert "inserted = inserted_row is not None" in record_function
    assert '"event_type": "SETUP_SENT"' in record_function
    assert "queue_trade_outcome_notification(conn, setup_sent_event)" in record_function
    assert "send_trade_outcome_notification(setup_sent_event)" in record_function

    # Setup-sent, entry-triggered or TP/SL events are accepted by the outcome
    # notification builder, each with a distinct stable event key.
    outcome_builder = notifications[
        notifications.index("def _trade_outcome_notification_content"):
        notifications.index("\ndef queue_trade_outcome_notification")
    ]
    assert '"SETUP_SENT", "TRIGGERED", "TP1", "TP2", "TP3", "TP4", "SL"' in outcome_builder
    assert 'title = f"{symbol} · {side} SETUP SENT · {timeframe}"' in outcome_builder
    assert 'title = f"{symbol} · {side} SETUP TRIGGERED · {timeframe}"' in outcome_builder
    assert 'event_key = f"trade-outcome:{identity}:{event_type}"' in outcome_builder

def test_demo_staged_tp_management_requires_four_target_setup():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "bool(trade.get(\"staged_management\")) and len(targets) >= 3" in code
    assert "tp1_done" in code and "tp2_done" in code and "tp3_done" in code
    assert "original_lot * (tp1_close_pct / 100.0)" in code
    assert "original_lot * (tp2_close_pct / 100.0)" in code
    assert "original_lot * (tp3_close_pct / 100.0)" in code
    assert "tp1_close_pct,tp2_close_pct,tp3_close_pct" in code
    assert 'targets[3]' in code
    assert 'realized_events.append(("TP4"' in code
    assert 'realized_events.append(("TP3"' in code
    assert 'float(trade["entry"]) if tp1_done' not in code
    assert "V1 has no break-even stop-management stage" in code
    assert "SET lot_size=%s,tp1_done=%s,tp2_done=%s,tp3_done=%s" in code
    assert "When a completed candle touches both SL and a target" in code


def test_demo_scaleout_plan_uses_tp3_tp4_half_and_preserves_open_legacy_trades():
    from app.demo_trading import _remaining_trade_fraction, _tp_scaleout_percentages

    new_trade = {
        "tp1_close_pct": 0.0, "tp2_close_pct": 0.0, "tp3_close_pct": 50.0,
        "tp1_done": False, "tp2_done": False, "tp3_done": False,
    }
    assert _tp_scaleout_percentages(new_trade) == (0.0, 0.0, 50.0)
    assert _remaining_trade_fraction(new_trade) == 1.0

    new_trade["tp1_done"] = True
    assert _remaining_trade_fraction(new_trade) == 1.0
    new_trade["tp2_done"] = True
    assert _remaining_trade_fraction(new_trade) == 1.0
    new_trade["tp3_done"] = True
    assert _remaining_trade_fraction(new_trade) == 0.5

    # Existing positions without an explicitly saved plan keep their old allocation.
    legacy_trade = {"tp1_done": True, "tp2_done": False, "tp3_done": False}
    assert _tp_scaleout_percentages(legacy_trade) == (50.0, 25.0, 12.5)
    assert _remaining_trade_fraction(legacy_trade) == 0.50
    legacy_trade["tp2_done"] = True
    assert _remaining_trade_fraction(legacy_trade) == 0.25
    legacy_trade["tp3_done"] = True
    assert _remaining_trade_fraction(legacy_trade) == 0.125



def test_demo_stop_after_partial_tp_closes_only_remaining_volume():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    management = code[code.index("def _manage_demo_market("):code.index("\ndef _drain_demo_setup_queue")]
    assert "final_lot = max(0.0, remaining_lot)" in management
    assert "_slice_pnl(final_lot, exit_price, False)" in management
    assert "(trade[\"id\"], reason, exit_price, final_lot, final_pnl, now)" in management


def test_demo_new_entries_require_four_correctly_ordered_targets():
    from app.demo_trading import _valid_four_targets

    assert _valid_four_targets("BUY", 100, 95, [105, 110, 115, 120])
    assert _valid_four_targets("SELL", 100, 105, [95, 90, 85, 80])
    assert not _valid_four_targets("BUY", 100, 95, [105, 110, 115])
    assert not _valid_four_targets("BUY", 100, 95, [105, 115, 110, 120])
    assert not _valid_four_targets("SELL", 100, 105, [95, 90, 92, 80])



def test_demo_trade_event_ledger_and_daily_realized_pnl_are_exposed():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS goldsight_demo_trade_events" in code
    assert "today_realized_pnl" in code
    assert 'ZoneInfo("Africa/Lagos")' in code
    assert 'trade["tp_events"] = events_by_trade.get(int(trade["id"]), [])' in code
    assert 'realized_events.append(("TP4"' in code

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
    assert 'current_lot = float(trade.get("lot_size") or 1.0)' in code
    assert "original_lot = current_lot / remaining_fraction" in code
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


def test_demo_auto_execution_obeys_settings_toggle() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    process = code[code.index("def process_demo_market("):code.index("\ndef process_demo_market_batch(")]
    assert "Every generated signal is looked up in Setup History" in process
    assert 'elif not account.get("auto_trade")' in process
    assert 'if should_drain_queue and account.get("auto_trade")' in process
    assert "MANUAL_APPROVAL_REQUIRED" in process
    assert "SETUP_NOT_PERSISTED" in process
    assert "save_workspace_setup_execution(" in process
    assert "UPDATE goldsight_setup_history" not in process
    assert "Auto Trade is OFF" in process
    assert 'account["auto_trade"]' not in process
    assert "get_tracked_quote" not in process
    initialization = code[code.index("def initialize_demo_store("):code.index("\ndef _account(")]
    assert "auto_trade BOOLEAN NOT NULL DEFAULT FALSE" in initialization




def test_demo_setup_queue_opens_only_after_fixed_lot_risk_and_margin_pass() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    queue = code[code.index("def _drain_demo_setup_queue("):code.index("\ndef process_demo_market(")]
    assert 'float(queued["entry"])' in queue
    assert "estimated_margin" in queue
    assert "ON CONFLICT (workspace_id,signal_key) DO NOTHING" in queue
    assert "demo_sizing_preview(" in queue
    assert 'if sizing.get("status") != "PASS"' in queue
    assert "risk_amount = float(sizing[\"estimated_loss_ngn\"])" in queue
    assert "lot_size = float(sizing.get(\"recommended_lot\")" in queue
    assert "_validate_demo_entry_quote(" in queue
    assert "get_tracked_quote" in queue
    assert "_effective_demo_risk_pct(account, open_risk_ngn)" in queue




def test_manual_demo_take_requires_saved_setup_and_risk_approval() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    take = code[code.index("def take_demo_setup("):code.index("\ndef close_demo_trade(")]
    assert "SELECT * FROM goldsight_setup_history WHERE id=%s FOR SHARE" in take
    assert "demo_sizing_preview(" in take
    assert 'if sizing.get("status") != "PASS"' in take
    assert "_demo_open_trade_limit(account)" in take
    assert "WHERE symbol=%s AND status=" in take
    assert "max_age_seconds" in take
    assert "age_seconds > max_age_seconds * 2" in take
    assert "setup_status not in {\"ACTIVE\", \"DETECTED\"}" in take
    assert "INSERT INTO goldsight_demo_trades" in take


def test_manual_demo_exit_records_latest_mark_and_manual_reason() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    close = code[code.index("def close_demo_trade("):code.index("\ndef set_demo_automation(")]
    assert "get_tracked_quote" in close
    assert "last_mark_price" in close
    assert "close_reason='MANUAL'" in close
    assert "balance=balance+%s" in close


def test_auto_trade_preference_persists_explicit_boolean_value() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    setter = code[code.index("def set_demo_automation("):code.index("\ndef get_demo_account(")]
    assert "auto_trade=%s" in setter
    assert "(bool(enabled)" in setter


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

    metrics = process_demo_market_batch(
        items, _connection=connection, _workspace_dispatch=False,
    )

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
            self.parameters = []

        def execute(self, query, params=None):
            self.queries.append(query)
            self.parameters.append(params)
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
    assert "SELECT d.*, h.provider AS setup_provider" in connection.queries[0]
    assert "LEFT JOIN goldsight_setup_history h" in connection.queries[0]
    assert "WHERE d.status='OPEN' AND d.symbol=%s" in connection.queries[0]
    assert connection.parameters[0] == ("EURUSD",)


def test_demo_pending_result_reports_rejection_and_expiry_reasons() -> None:
    from app.demo_trading import _demo_pending_result

    assert _demo_pending_result(
        None, {"status": "REJECTED", "reason": "Fixed-lot risk exceeds the demo limit."}, 0, False,
    ) == ("REJECTED", "Fixed-lot risk exceeds the demo limit.")
    assert _demo_pending_result(
        None, {"status": "EXPIRED", "reason": "Setup expired before automatic demo entry."}, 0, False,
    ) == ("EXPIRED", "Setup expired before automatic demo entry.")


def test_demo_pending_result_distinguishes_capacity_from_same_symbol_block() -> None:
    from app.demo_trading import _demo_pending_result

    pending = {"status": "PENDING", "reason": ""}
    assert _demo_pending_result(None, pending, 3, False) == (
        "WAITING_FOR_CAPACITY", "All 3 demo trade slots are occupied.",
    )
    assert _demo_pending_result(None, pending, 1, True) == (
        "WAITING_FOR_SYMBOL", "A demo position for this instrument is already open.",
    )


def test_demo_pending_result_reports_open_and_already_executed_states() -> None:
    from app.demo_trading import _demo_pending_result

    assert _demo_pending_result(
        {"id": 1, "status": "OPEN"},
        {"status": "TRIGGERED", "reason": "Automatically opened at a fresh same-provider executable quote after risk and margin checks passed."},
        1, False,
    ) == ("OPENED", "A demo position is open for this setup in the current workspace.")
    assert _demo_pending_result(
        {"id": 1, "status": "CLOSED"},
        {"status": "TRIGGERED", "reason": "This setup already has a demo trade; duplicate execution prevented."},
        0, False,
    ) == ("ALREADY_EXECUTED", "This setup already has a recorded demo trade; duplicate execution was prevented.")


def test_demo_queue_disposition_updates_pending_order_and_workspace_overlay(monkeypatch) -> None:
    from datetime import datetime, timezone
    from app.demo_trading import _record_demo_queue_disposition

    class FakeConnection:
        def __init__(self):
            self.calls = []

        def execute(self, query, params=None):
            self.calls.append((query, params))
            return self

    saved = []
    monkeypatch.setattr(
        "app.demo_trading.save_workspace_setup_execution",
        lambda *args: saved.append(args),
    )
    connection = FakeConnection()
    now = datetime(2026, 12, 11, 10, 50, tzinfo=timezone.utc)
    queued = {"pending_id": 9, "setup_id": 42, "signal_key": "USDJPY:15m:SELL:key"}

    _record_demo_queue_disposition(
        connection,
        queued,
        "OPENED",
        "Automatically opened at a fresh same-provider executable quote.",
        now,
        pending_status="TRIGGERED",
        triggered_at=now,
    )

    assert len(connection.calls) == 1
    assert "SET status=%s, reason=%s, triggered_at=%s" in connection.calls[0][0]
    assert connection.calls[0][1] == (
        "TRIGGERED",
        "Automatically opened at a fresh same-provider executable quote.",
        now,
        9,
    )
    assert saved == [(
        connection,
        42,
        "USDJPY:15m:SELL:key",
        "OPENED",
        "Automatically opened at a fresh same-provider executable quote.",
        now,
    )]


def test_demo_queue_sync_repairs_stale_queued_cards_from_demo_ledger(monkeypatch) -> None:
    from datetime import datetime, timezone
    from app.demo_trading import _sync_workspace_demo_execution_states

    class FakeResult:
        def __init__(self, one=None, many=None):
            self.one = one
            self.many = many or []

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.many

    class FakeConnection:
        def execute(self, query, params=None):
            if "FROM goldsight_demo_pending_orders p" in query:
                return FakeResult(many=[
                    {
                        "pending_id": 1, "setup_id": 10, "signal_key": "BTCUSD:4h:SELL:1",
                        "symbol": "BTCUSD", "status": "TRIGGERED",
                        "reason": "Automatically opened at a fresh same-provider executable quote.",
                        "trade_id": 101, "trade_status": "OPEN",
                    },
                    {
                        "pending_id": 2, "setup_id": 11, "signal_key": "EURGBP:4h:SELL:2",
                        "symbol": "EURGBP", "status": "EXPIRED",
                        "reason": "Setup History has already invalidated or completed this setup.",
                        "trade_id": None, "trade_status": None,
                    },
                ])
            if "SELECT setup_id, demo_execution_status, demo_execution_reason" in query:
                return FakeResult(many=[
                    {"setup_id": 10, "demo_execution_status": "QUEUED", "demo_execution_reason": "Waiting for queue."},
                    {"setup_id": 11, "demo_execution_status": "QUEUED", "demo_execution_reason": "Waiting for queue."},
                ])
            if "SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'" in query:
                return FakeResult(one={"n": 1})
            if "SELECT DISTINCT symbol FROM goldsight_demo_trades WHERE status='OPEN'" in query:
                return FakeResult(many=[{"symbol": "BTCUSD"}])
            if "SELECT max_open_trades FROM goldsight_demo_account" in query:
                return FakeResult(one={"max_open_trades": 3})
            raise AssertionError(f"Unexpected query: {query}")

    saved = []
    monkeypatch.setattr(
        "app.demo_trading.save_workspace_setup_execution",
        lambda *args: saved.append(args),
    )
    now = datetime(2026, 12, 11, 10, 50, tzinfo=timezone.utc)

    updated = _sync_workspace_demo_execution_states(FakeConnection(), now)

    assert updated == 2
    assert [(item[1], item[3]) for item in saved] == [
        (10, "OPENED"),
        (11, "EXPIRED"),
    ]
    assert saved[0][4] == "A demo position is open for this setup in the current workspace."
    assert saved[1][4] == "Setup History has already invalidated or completed this setup."


def test_demo_queue_sync_expires_pending_entry_after_setup_hits_tp1(monkeypatch) -> None:
    from datetime import datetime, timezone
    from app.demo_trading import _sync_workspace_demo_execution_states

    class FakeResult:
        def __init__(self, one=None, many=None):
            self.one = one
            self.many = many or []

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.many

    class FakeConnection:
        def __init__(self):
            self.updates = []

        def execute(self, query, params=None):
            if "FROM goldsight_demo_pending_orders p" in query:
                assert "JOIN goldsight_setup_history h ON h.id=p.setup_id" in query
                return FakeResult(many=[{
                    "pending_id": 44,
                    "setup_id": 77,
                    "signal_key": "BTCUSD:4h:SELL:tp1-pending",
                    "symbol": "BTCUSD",
                    "status": "PENDING",
                    "reason": "Setup is waiting for the next demo queue pass.",
                    "setup_status": "TP1_HIT",
                    "trade_id": None,
                    "trade_status": None,
                }])
            if "SELECT setup_id, demo_execution_status, demo_execution_reason" in query:
                return FakeResult(many=[{
                    "setup_id": 77,
                    "demo_execution_status": "QUEUED",
                    "demo_execution_reason": "Setup is waiting for the next demo queue pass.",
                }])
            if "SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'" in query:
                return FakeResult(one={"n": 0})
            if "SELECT DISTINCT symbol FROM goldsight_demo_trades WHERE status='OPEN'" in query:
                return FakeResult(many=[])
            if "SELECT max_open_trades FROM goldsight_demo_account" in query:
                return FakeResult(one={"max_open_trades": 3})
            if "UPDATE goldsight_demo_pending_orders" in query:
                self.updates.append((query, params))
                return FakeResult()
            raise AssertionError(f"Unexpected query: {query}")

    saved = []
    monkeypatch.setattr(
        "app.demo_trading.save_workspace_setup_execution",
        lambda *args: saved.append(args),
    )
    connection = FakeConnection()
    now = datetime(2026, 12, 11, 11, 40, tzinfo=timezone.utc)

    updated = _sync_workspace_demo_execution_states(connection, now)

    expected_reason = (
        "TP1 was hit before a demo position opened; "
        "the pending demo entry was canceled to prevent a late fill."
    )
    assert updated == 1
    assert len(connection.updates) == 1
    assert "SET status='EXPIRED', reason=%s" in connection.updates[0][0]
    assert connection.updates[0][1] == (expected_reason, 44)
    assert saved == [(
        connection,
        77,
        "BTCUSD:4h:SELL:tp1-pending",
        "EXPIRED",
        expected_reason,
        now,
    )]




def test_demo_quote_management_reconciles_statuses_even_without_active_symbols() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    management = code[
        code.index("def process_demo_quote_management_batch"):
        code.index("def take_demo_setup")
    ]
    assert "_sync_workspace_demo_execution_states(conn)" in management
    assert management.index("_sync_workspace_demo_execution_states(conn)") < management.index("if not symbols:")


def test_demo_position_management_ignores_candles_that_started_before_open():
    from datetime import datetime, timezone
    from app.demo_trading import _candle_started_after_trade_open

    opened_at = datetime(2026, 12, 5, 20, 32, tzinfo=timezone.utc)
    assert not _candle_started_after_trade_open(
        int(datetime(2026, 12, 5, 20, 0, tzinfo=timezone.utc).timestamp()),
        opened_at,
    )
    assert _candle_started_after_trade_open(
        int(datetime(2026, 12, 6, 0, 0, tzinfo=timezone.utc).timestamp()),
        opened_at,
    )


def test_demo_position_management_uses_setup_history_and_same_provider_market_data():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    management = code[code.index("def _manage_demo_market"):code.index("\ndef _demo_pending_result")]
    assert "h.provider AS setup_provider" in management
    assert "h.status AS setup_status" in management
    assert "h.reached_target AS setup_reached_target" in management
    assert "h.targets_hit AS setup_targets_hit" in management
    assert "same_provider_source(" in management
    assert "_candle_started_after_trade_open" in management
    assert "_demo_timeframe_can_manage" in management


def test_demo_trade_history_progress_recovers_each_target_and_tp4():
    from app.demo_trading import _demo_history_target_indices

    assert _demo_history_target_indices({
        "setup_status": "ACTIVE", "setup_reached_target": 2, "setup_targets_hit": [0, 1],
    }) == {0, 1}
    assert _demo_history_target_indices({
        "setup_status": "TP3_HIT", "setup_reached_target": 3, "setup_targets_hit": [],
    }) == {0, 1, 2}
    assert _demo_history_target_indices({
        "setup_status": "TP4_HIT", "setup_reached_target": 4, "setup_targets_hit": [],
    }) == {0, 1, 2, 3}


def test_demo_trade_can_be_managed_by_equal_or_finer_timeframe_candles():
    from app.demo_trading import _demo_timeframe_can_manage

    assert _demo_timeframe_can_manage("4h", "5m")
    assert _demo_timeframe_can_manage("4h", "1h")
    assert _demo_timeframe_can_manage("15m", "15m")
    assert not _demo_timeframe_can_manage("5m", "15m")
    assert not _demo_timeframe_can_manage("15m", "1h")


def test_demo_quote_monitor_detects_tp_and_sl_crossings():
    from app.demo_trading import _demo_quote_level_crossed

    assert _demo_quote_level_crossed(43621.55, 43240.0, 43254.50, "SELL", "TP")
    assert _demo_quote_level_crossed(43240.0, 43720.0, 43713.31, "SELL", "SL")
    assert _demo_quote_level_crossed(43000.0, 43100.0, 43050.0, "BUY", "TP")
    assert _demo_quote_level_crossed(43100.0, 42900.0, 42950.0, "BUY", "SL")
    assert not _demo_quote_level_crossed(43300.0, 43350.0, 43254.50, "SELL", "TP")


def test_demo_position_closes_at_tp4_when_setup_history_already_recorded_tp4(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _manage_demo_market

    now = datetime.now(timezone.utc)
    trade = {
        "id": 71, "symbol": "BTCUSD", "timeframe": "4h", "side": "SELL",
        "entry": 43621.55, "stop_loss": 43713.31, "take_profit": 43529.79,
        "risk_amount": 1000.0, "status": "OPEN",
        "opened_at": now - timedelta(hours=2),
        "signal_candle_time": int((now - timedelta(hours=4)).timestamp()),
        "last_mark_price": 43391.02,
        "target_levels": "[43529.79, 43438.03, 43346.26, 43254.50]",
        "lot_size": 0.03, "contract_size": 1.0, "quote_to_account_rate": 1.0,
        "staged_management": True, "partial_pnl": 0.0,
        "tp1_done": False, "tp2_done": False, "tp3_done": False,
        "tp1_close_pct": 15.0, "tp2_close_pct": 25.0, "tp3_close_pct": 30.0,
        "setup_provider": "Binance public spot API (Vision fallback)",
        "setup_status": "TP4_HIT", "setup_reached_target": 4,
        "setup_targets_hit": [0, 1, 2, 3],
    }

    class FakeResult:
        def __init__(self, rows=None):
            self.rows = rows or []

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return None

    class FakeConnection:
        def __init__(self):
            self.statements = []

        def execute(self, sql, params=None):
            self.statements.append((sql, params))
            if "SELECT d.*, h.provider AS setup_provider" in sql:
                return FakeResult([trade])
            return FakeResult()

    connection = FakeConnection()
    monkeypatch.setattr("app.demo_trading.database_configured", lambda: True)
    monkeypatch.setattr(
        "app.market_data_manager.get_tracked_quote",
        lambda symbol: {
            "status": "LIVE", "provider": "OANDA v20 API", "price": 43391.02,
            "updated_at": now.isoformat(),
        },
    )
    market_data = {
        "status": "LIVE",
        "provider": "OANDA v20 API",
        "candles": [{
            "time": int((now - timedelta(minutes=5)).timestamp()),
            "open": 43395.0, "high": 43400.0, "low": 43380.0,
            "close": 43391.02, "closed": True,
        }],
    }

    changed = _manage_demo_market(
        "BTCUSD", "5m", market_data, allow_new_entries=False, connection=connection,
    )

    assert changed is True
    close_updates = [
        (sql, params) for sql, params in connection.statements
        if "close_reason='TP4'" in sql
    ]
    assert len(close_updates) == 1
    assert close_updates[0][1][1] == 43254.50
    tp4_events = [
        (sql, params) for sql, params in connection.statements
        if "INSERT INTO goldsight_demo_trade_events" in sql and params[1] == "TP4"
    ]
    assert len(tp4_events) == 1
    assert tp4_events[0][1][2] == 43254.50


def test_demo_account_exposes_setup_provider_for_each_position():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    account = code[code.index("def get_demo_account"):code.index("\ndef reset_demo_account")]
    assert "h.provider AS setup_provider" in account



def test_demo_position_replays_same_provider_finer_candles_to_recover_tp4_after_retrace(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _manage_demo_market

    now = datetime.now(timezone.utc)
    trade = {
        "id": 72, "symbol": "BTCUSD", "timeframe": "4h", "side": "SELL",
        "entry": 43621.55, "stop_loss": 43713.31, "take_profit": 43529.79,
        "risk_amount": 1000.0, "status": "OPEN",
        "opened_at": now - timedelta(hours=2),
        "signal_candle_time": int((now - timedelta(hours=4)).timestamp()),
        "last_mark_price": 43391.02,
        "target_levels": "[43529.79, 43438.03, 43346.26, 43254.50]",
        "lot_size": 0.03, "contract_size": 1.0, "quote_to_account_rate": 1.0,
        "staged_management": True, "partial_pnl": 0.0,
        "tp1_done": False, "tp2_done": False, "tp3_done": False,
        "tp1_close_pct": 15.0, "tp2_close_pct": 25.0, "tp3_close_pct": 30.0,
        "setup_provider": "Binance public spot API (Vision fallback)",
        "setup_status": "ACTIVE", "setup_reached_target": 0,
        "setup_targets_hit": [],
    }

    class FakeResult:
        def __init__(self, rows=None):
            self.rows = rows or []

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return None

    class FakeConnection:
        def __init__(self):
            self.statements = []

        def execute(self, sql, params=None):
            self.statements.append((sql, params))
            if "SELECT d.*, h.provider AS setup_provider" in sql:
                return FakeResult([trade])
            return FakeResult()

    connection = FakeConnection()
    monkeypatch.setattr("app.demo_trading.database_configured", lambda: True)
    monkeypatch.setattr(
        "app.market_data_manager.get_tracked_quote",
        lambda symbol: {
            "status": "LIVE", "provider": "OANDA v20 API", "price": 43391.02,
            "updated_at": now.isoformat(),
        },
    )
    market_data = {
        "status": "LIVE",
        "provider": "Binance public spot API (Vision fallback)",
        "candles": [
            {
                "time": int((now - timedelta(minutes=10)).timestamp()),
                "open": 43390.0, "high": 43395.0, "low": 43240.0,
                "close": 43391.02, "closed": True,
            },
            {
                "time": int((now - timedelta(minutes=5)).timestamp()),
                "open": 43391.02, "high": 43400.0, "low": 43380.0,
                "close": 43391.02, "closed": True,
            },
        ],
    }

    changed = _manage_demo_market(
        "BTCUSD", "5m", market_data, allow_new_entries=False, connection=connection,
    )

    assert changed is True
    close_updates = [
        (sql, params) for sql, params in connection.statements
        if "close_reason='TP4'" in sql
    ]
    assert len(close_updates) == 1
    assert close_updates[0][1][1] == 43254.50
    tp4_events = [
        (sql, params) for sql, params in connection.statements
        if "INSERT INTO goldsight_demo_trade_events" in sql and params[1] == "TP4"
    ]
    assert len(tp4_events) == 1
    assert tp4_events[0][1][2] == 43254.50


def test_demo_slice_pnl_treats_stop_at_entry_as_zero_residual_loss():
    from app.demo_trading import _demo_slice_pnl

    trade = {
        "entry": 0.83389,
        "stop_loss": 0.83389,  # Stop has already been moved to breakeven.
        "side": "SELL",
        "risk_amount": 5000.0,
    }
    assert _demo_slice_pnl(trade, lot=0.06, exit_price=0.83389, original_lot=0.12) == 0.0


def test_demo_slice_pnl_preserves_signed_profit_and_loss_on_risk_based_fallback():
    from app.demo_trading import _demo_slice_pnl

    trade = {
        "entry": 0.83389,
        "stop_loss": 0.83889,
        "side": "SELL",
        "risk_amount": 5000.0,
    }
    profit = _demo_slice_pnl(trade, lot=0.06, exit_price=0.82889, original_lot=0.12)
    loss = _demo_slice_pnl(trade, lot=0.06, exit_price=0.83889, original_lot=0.12)
    assert profit == 2500.0
    assert loss == -2500.0


def test_demo_result_classifies_non_negative_sl_close_as_profit():
    from app.demo_trading import _demo_result_reason

    assert _demo_result_reason("SL", 4253.24) == "PROFIT"
    assert _demo_result_reason("SL", 0.0) == "PROFIT"
    assert _demo_result_reason("SL", -1470.15) == "SL"
    assert _demo_result_reason("TP4", 10174.60) == "TP4"


def test_demo_store_migrates_historical_non_loss_sl_rows_to_profit():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    startup = code[code.index("def initialize_demo_store"):code.index("\ndef _account")]
    assert "SET close_reason='PROFIT'" in startup
    assert "WHERE status='CLOSED' AND UPPER(COALESCE(close_reason,''))='SL'" in startup
    assert "AND pnl IS NOT NULL AND pnl >= 0" in startup


def test_demo_settlement_keeps_mechanical_sl_event_but_persists_net_result():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    management = code[code.index("def _manage_demo_market"):code.index("\ndef _drain_demo_setup_queue")]
    assert "_demo_result_reason(\"SL\", total_pnl)" in management
    assert "(trade[\"id\"], reason, exit_price, final_lot, final_pnl, now)" in management


def test_demo_engine_persists_timestamp_for_the_last_same_provider_position_mark():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS last_mark_at TIMESTAMPTZ" in code
    assert "SET last_mark_price=%s,last_mark_at=%s WHERE id=%s" in code
    assert 'last_mark_at":t["last_mark_at"].isoformat() if t.get("last_mark_at") else None' in code


def test_demo_position_timestamp_uses_original_provider_quote_time_when_available():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    assert "quote_stamp if quote_matches_setup and quote_stamp else now" in code


def test_demo_open_sell_position_marks_from_executable_ask_without_candles(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _manage_demo_market

    now = datetime.now(timezone.utc)
    quote_time = now - timedelta(seconds=5)
    trade = {
        "id": 88, "symbol": "NZDUSD", "timeframe": "4h", "side": "SELL",
        "entry": 0.53776, "stop_loss": 0.53828, "take_profit": 0.53724,
        "risk_amount": 9000.0, "status": "OPEN",
        "opened_at": now - timedelta(minutes=30),
        "signal_candle_time": int((now - timedelta(hours=4)).timestamp()),
        "last_mark_price": 0.53776,
        "target_levels": "[0.53724, 0.53672, 0.53619, 0.53567]",
        "lot_size": 0.12, "contract_size": 100000.0,
        "quote_to_account_rate": 1500.0, "staged_management": True,
        "partial_pnl": 0.0, "tp1_done": False, "tp2_done": False,
        "tp3_done": False, "tp1_close_pct": 15.0, "tp2_close_pct": 25.0,
        "tp3_close_pct": 30.0,
        "setup_provider": "OANDA v20 API",
        "setup_status": "ACTIVE", "setup_reached_target": 0,
        "setup_targets_hit": [],
    }

    class FakeResult:
        def __init__(self, rows=None):
            self.rows = rows or []

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return None

    class FakeConnection:
        def __init__(self):
            self.statements = []

        def execute(self, sql, params=None):
            self.statements.append((sql, params))
            if "SELECT d.*, h.provider AS setup_provider" in sql:
                return FakeResult([trade])
            return FakeResult()

    connection = FakeConnection()
    monkeypatch.setattr("app.demo_trading.database_configured", lambda: True)
    monkeypatch.setattr(
        "app.market_data_manager.get_tracked_quote",
        lambda symbol: {
            "status": "LIVE",
            "provider": "OANDA v20 API · pricing feed",
            "price": 0.53750,
            "bid": 0.53749,
            "ask": 0.53751,
            "updated_at": quote_time.isoformat(),
        },
    )

    _manage_demo_market(
        "NZDUSD",
        "5m",
        {"status": "OFFLINE", "provider": None, "candles": []},
        allow_new_entries=False,
        connection=connection,
    )

    mark_updates = [
        (sql, params) for sql, params in connection.statements
        if "SET last_mark_price=%s,last_mark_at=%s WHERE id=%s" in sql
    ]
    assert len(mark_updates) == 1
    # SELL positions close at the executable ask, not the quote midpoint.
    assert mark_updates[0][1][0] == 0.53751
    assert mark_updates[0][1][1] == quote_time
    assert mark_updates[0][1][2] == 88


def test_recorder_skips_demo_batch_for_failed_candle_scan_and_keeps_quote_manager():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "setup_recorder.py"
    code = source.read_text(encoding="utf-8")
    unavailable_branch = code[code.index("response_code = getattr(result, \"status_code\", None)"):code.index("except Exception as exc:", code.index("response_code = getattr(result, \"status_code\", None)"))]
    assert 'demo_status="SKIPPED_SCAN_UNAVAILABLE"' in unavailable_branch
    assert 'demo_batch_items.append((symbol, timeframe, tick_only_market_data, False))' not in unavailable_branch
    assert "async def _demo_management_loop()" in code
    assert "process_demo_quote_management_batch" in code


def test_demo_account_restores_original_stop_for_open_legacy_break_even_trade_only():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    account_reader = code[code.index("def get_demo_account("):code.index("\ndef initialize_clean_v1_demo_history")]
    assert "UPDATE goldsight_demo_trades AS d" in account_reader
    assert "SET stop_loss = h.stop_loss" in account_reader
    assert "d.status = 'OPEN'" in account_reader
    assert "d.stop_loss = d.entry" in account_reader
    assert "d.setup_id = h.id" in account_reader
    assert "d.side = h.side" in account_reader
    assert "h.stop_loss <> d.entry" in account_reader
    assert "d.side = 'BUY' AND h.stop_loss < d.entry" in account_reader


def test_demo_recovers_closed_legacy_break_even_exit_when_setup_has_target_progress():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    recovery = code[code.index("def _recover_legacy_break_even_demo_trades"):code.index("\ndef get_demo_account")]
    assert "d.status='CLOSED'" in recovery
    assert "d.stop_loss-d.entry" in recovery
    assert "e.event_type='SL'" in recovery
    assert "e.price-d.entry" in recovery
    assert "h.status IN ('TP1_HIT','TP2_HIT','TP3_HIT')" in recovery
    assert "trade-outcome:' || h.id::text || ':SL" in recovery
    assert "setup_original_sl_at" in recovery
    assert "jsonb_array_length(COALESCE(h.targets_hit,'[]'::jsonb)) > 0" in recovery
    assert "SET event_type='LEGACY_BE_RECOVERED'" in recovery
    assert "status='OPEN',closed_at=NULL,exit_price=NULL" in recovery
    assert "SET status='CLOSED',closed_at=%s,exit_price=%s" in recovery
    assert "stop_loss=%s,lot_size=%s" in recovery
    account_reader = code[code.index("def get_demo_account"):code.index("\ndef initialize_clean_v1_demo_history")]
    assert "_recover_legacy_break_even_demo_trades(conn)" in account_reader


def test_demo_records_reached_targets_before_settling_same_candle_stop():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    manager = code[code.index("def _manage_demo_market"):code.index("\ndef _drain_demo_setup_queue")]
    target_processing = manager.index("Apply every reached TP milestone before settling any SL")
    stop_settlement = manager.index("if hit_sl:", target_processing)
    assert target_processing < stop_settlement
    assert "balance_delta = newly_realized + final_pnl" in manager
    assert "tp1_done=%s,tp2_done=%s,tp3_done=%s" in manager
    assert "reached_final_target" in manager


def test_demo_break_even_recovery_keeps_original_sl_after_tp_progress():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    recovery = code[code.index("def _recover_legacy_break_even_demo_trades"):code.index("\ndef get_demo_account")]
    assert "if trade.get(\"setup_original_sl_at\")" in recovery
    assert "_demo_slice_pnl(trade, final_lot, float(original_stop), original_lot)" in recovery
    assert "result_reason = _demo_result_reason(\"SL\", total_pnl)" in recovery
    assert "UPDATE goldsight_demo_trade_events" in recovery
    assert "SET status='OPEN',closed_at=NULL,exit_price=NULL" in recovery


def test_demo_break_even_recovery_reopens_only_when_original_sl_was_not_hit():
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "demo_trading.py"
    code = source.read_text(encoding="utf-8")
    recovery = code[code.index("def _recover_legacy_break_even_demo_trades"):code.index("\ndef get_demo_account")]
    assert "setup_original_sl_at" in recovery
    assert "else:\n            # No hit at the original SL" in recovery
    assert "stop_loss=%s,lot_size=%s" in recovery


def test_demo_entry_quote_requires_fresh_same_provider_executable_price():
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _validate_demo_entry_quote

    now = datetime.now(timezone.utc)
    quote = {
        "symbol": "EURUSD",
        "provider": "OANDA v20 API · pricing feed",
        "status": "LIVE",
        "quote_type": "broker_quote",
        "bid": 1.1000,
        "ask": 1.1001,
        "spread": 0.0001,
        "updated_at": (now - timedelta(seconds=5)).isoformat(),
    }
    result = _validate_demo_entry_quote(
        symbol="EURUSD",
        side="BUY",
        planned_entry=1.1000,
        stop_loss=1.0990,
        take_profits=[1.1010, 1.1020, 1.1030, 1.1040],
        setup_provider="OANDA v20 API",
        signal_time=now - timedelta(minutes=1),
        quote=quote,
        now=now,
    )
    assert result["status"] == "READY"
    assert result["entry"] == quote["ask"]
    assert result["entry_drift_r"] <= 0.20


def test_demo_entry_quote_rejects_stale_wrong_provider_and_chased_price():
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _validate_demo_entry_quote

    now = datetime.now(timezone.utc)
    base = {
        "symbol": "XAUUSD",
        "provider": "Exness Trader API",
        "status": "LIVE",
        "quote_type": "broker_quote",
        "bid": 4000.0,
        "ask": 4000.2,
        "spread": 0.2,
        "updated_at": now.isoformat(),
    }
    args = {
        "symbol": "XAUUSD",
        "side": "BUY",
        "planned_entry": 4000.0,
        "stop_loss": 3990.0,
        "take_profits": [4010.0, 4020.0, 4030.0, 4040.0],
        "setup_provider": "Exness Trader API",
        "signal_time": now - timedelta(minutes=1),
        "now": now,
    }
    stale = _validate_demo_entry_quote(
        **args, quote={**base, "updated_at": (now - timedelta(minutes=2)).isoformat()}
    )
    wrong_provider = _validate_demo_entry_quote(
        **args, quote={**base, "provider": "OANDA v20 API"}
    )
    reference_quote = _validate_demo_entry_quote(
        **args, quote={**base, "quote_type": "reference_quote"}
    )
    chased = _validate_demo_entry_quote(
        **args, quote={**base, "bid": 4002.5, "ask": 4002.7, "spread": 0.2}
    )
    assert stale["status"] == "WAIT"
    assert wrong_provider["status"] == "WAIT"
    assert reference_quote["status"] == "WAIT"
    assert chased["status"] == "EXPIRED"


def test_demo_queue_does_not_let_one_waiting_quote_block_later_setups(monkeypatch) -> None:
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _drain_demo_setup_queue

    now = datetime.now(timezone.utc)
    queued_items = [
        {
            "pending_id": 1, "setup_id": 101, "signal_key": "BTCUSD:4h:SELL:first",
            "symbol": "BTCUSD", "timeframe": "4h", "side": "SELL",
            "signal_time": now - timedelta(minutes=5), "entry": 100.0,
            "stop_loss": 102.0, "take_profits": [98.0, 96.0, 94.0, 92.0],
            "confidence": 90, "setup_provider": "OANDA v20 API", "setup_status": "ACTIVE",
        },
        {
            "pending_id": 2, "setup_id": 102, "signal_key": "EURUSD:1h:BUY:second",
            "symbol": "EURUSD", "timeframe": "1h", "side": "BUY",
            "signal_time": now - timedelta(minutes=5), "entry": 1.1000,
            "stop_loss": 1.0900, "take_profits": [1.1100, 1.1200, 1.1300, 1.1400],
            "confidence": 91, "setup_provider": "OANDA v20 API", "setup_status": "ACTIVE",
        },
    ]

    class FakeResult:
        def __init__(self, one=None, many=None):
            self.one = one
            self.many = many or []

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.many

    class FakeConnection:
        def __init__(self):
            self.pending_updates = []
            self.inserted = False

        def execute(self, query, params=None):
            if "SELECT count(*) AS n FROM goldsight_demo_trades WHERE status='OPEN'" in query:
                return FakeResult(one={"n": 0})
            if "FROM goldsight_demo_pending_orders p" in query:
                assert "LIMIT 100" in query
                return FakeResult(many=queued_items)
            if "UPDATE goldsight_demo_pending_orders" in query:
                self.pending_updates.append((query, params))
                return FakeResult()
            if "SELECT 1 FROM goldsight_demo_trades WHERE symbol=%s" in query:
                return FakeResult(one=None)
            if "COALESCE(SUM(estimated_margin),0)" in query:
                return FakeResult(one={"total": 0.0})
            if "SELECT risk_amount, staged_management" in query:
                return FakeResult(many=[])
            if "INSERT INTO goldsight_demo_trades" in query:
                self.inserted = True
                return FakeResult(one={"id": 501})
            if "SELECT count(*) AS n FROM goldsight_demo_pending_orders" in query:
                return FakeResult(one={"n": 1})
            raise AssertionError(f"Unexpected query: {query}")

    validation_calls = []

    def validate_entry(**kwargs):
        validation_calls.append(kwargs["symbol"])
        if kwargs["symbol"] == "BTCUSD":
            return {
                "status": "WAIT",
                "entry": None,
                "reason": "No tracked executable quote is currently available for BTCUSD.",
            }
        return {
            "status": "READY",
            "entry": 1.1001,
            "reason": "Fresh same-provider executable entry validated.",
            "quote_age_seconds": 2,
            "entry_drift_r": 0.01,
        }

    saved = []
    monkeypatch.setattr("app.demo_trading._validate_demo_entry_quote", validate_entry)
    monkeypatch.setattr(
        "app.demo_trading.demo_sizing_preview",
        lambda **kwargs: {
            "status": "PASS",
            "estimated_loss_ngn": 3000.0,
            "recommended_lot": 0.08,
            "quote_to_ngn_rate": 1500.0,
            "estimated_margin_ngn": 1000.0,
        },
    )
    monkeypatch.setattr("app.demo_trading._open_demo_risk_exposure", lambda conn: 0.0)
    monkeypatch.setattr(
        "app.demo_trading.save_workspace_setup_execution",
        lambda *args: saved.append(args),
    )
    monkeypatch.setattr("app.market_data_manager.get_tracked_quote", lambda symbol: {"symbol": symbol})

    connection = FakeConnection()
    account = {"balance": 300000.0, "risk_per_trade_pct": 1.0, "max_open_trades": 3}

    opened, remaining = _drain_demo_setup_queue(connection, account, now)

    assert validation_calls == ["BTCUSD", "EURUSD"]
    assert opened == 1
    assert remaining == 1
    assert connection.inserted is True
    assert [item[3] for item in saved] == ["QUEUED", "OPENED"]
    assert "No tracked executable quote" in saved[0][4]


def test_demo_entry_quote_wait_reasons_identify_the_actual_validation_failure():
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _validate_demo_entry_quote

    now = datetime.now(timezone.utc)
    base = {
        "symbol": "XAUUSD",
        "provider": "Exness Trader API",
        "status": "LIVE",
        "quote_type": "broker_quote",
        "bid": 4000.0,
        "ask": 4000.2,
        "spread": 0.2,
        "updated_at": now.isoformat(),
    }
    args = {
        "symbol": "XAUUSD",
        "side": "BUY",
        "planned_entry": 4000.0,
        "stop_loss": 3990.0,
        "take_profits": [4010.0, 4020.0, 4030.0, 4040.0],
        "setup_provider": "Exness Trader API",
        "signal_time": now - timedelta(minutes=1),
        "now": now,
    }

    no_quote = _validate_demo_entry_quote(**args, quote=None)
    stale = _validate_demo_entry_quote(
        **args, quote={**base, "updated_at": (now - timedelta(minutes=2)).isoformat()}
    )
    wrong_provider = _validate_demo_entry_quote(
        **args, quote={**base, "provider": "OANDA v20 API"}
    )
    reference = _validate_demo_entry_quote(
        **args, quote={**base, "quote_type": "reference_quote"}
    )

    assert no_quote["status"] == stale["status"] == wrong_provider["status"] == reference["status"] == "WAIT"
    assert "No tracked executable quote" in no_quote["reason"]
    assert "stale" in stale["reason"].lower() and "120 seconds" in stale["reason"]
    assert "Provider mismatch" in wrong_provider["reason"]
    assert "reference_quote" in reference["reason"]


def test_demo_entry_quote_uses_bid_for_sell_entry():
    from datetime import datetime, timedelta, timezone
    from app.demo_trading import _validate_demo_entry_quote

    now = datetime.now(timezone.utc)
    quote = {
        "symbol": "GBPUSD",
        "provider": "Exness Trader API · tick feed",
        "status": "LIVE",
        "quote_type": "broker_quote",
        "bid": 1.3000,
        "ask": 1.3001,
        "spread": 0.0001,
        "updated_at": (now - timedelta(seconds=2)).isoformat(),
    }
    result = _validate_demo_entry_quote(
        symbol="GBPUSD",
        side="SELL",
        planned_entry=1.3000,
        stop_loss=1.3010,
        take_profits=[1.2990, 1.2980, 1.2970, 1.2960],
        setup_provider="Exness Trader API",
        signal_time=now - timedelta(minutes=1),
        quote=quote,
        now=now,
    )
    assert result["status"] == "READY"
    assert result["entry"] == quote["bid"]


def test_demo_aggregate_open_risk_ceiling_respects_remaining_staged_volume():
    from app.demo_trading import (
        MAX_TOTAL_OPEN_RISK_PCT,
        _effective_demo_risk_pct,
        _open_demo_risk_exposure,
    )

    class FakeConnection:
        def execute(self, query):
            assert "WHERE status='OPEN'" in query
            class Result:
                def fetchall(self):
                    return [
                        {
                            "risk_amount": 10_000,
                            "staged_management": True,
                            "tp1_close_pct": 0,
                            "tp2_close_pct": 0,
                            "tp3_close_pct": 50,
                            "tp1_done": False,
                            "tp2_done": False,
                            "tp3_done": True,
                        },
                        {"risk_amount": 5_000, "staged_management": False},
                    ]
            return Result()

    open_risk = _open_demo_risk_exposure(FakeConnection())
    assert open_risk == 10_000
    account = {"balance": 300_000, "risk_per_trade_pct": 5}
    assert _effective_demo_risk_pct(account, open_risk) == 5
    assert _effective_demo_risk_pct(account, 29_500) == 0
    assert MAX_TOTAL_OPEN_RISK_PCT == 10.0




def test_demo_quote_management_batch_only_processes_open_or_pending_symbols(monkeypatch):
    from app.demo_trading import process_demo_quote_management_batch

    class FakeResult:
        def fetchall(self):
            return [{"symbol": "XAUUSD"}, {"symbol": "BTCUSD"}]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, query, params=None):
            if "set_config('tradesight.workspace_id'" in query:
                return FakeResult()
            if "FROM goldsight_demo_pending_orders p" in query:
                return FakeResult()
            assert "status='OPEN'" in query
            assert "status='PENDING'" in query
            return FakeResult()

    connection = FakeConnection()
    processed = []
    monkeypatch.setattr("app.demo_trading.database_configured", lambda: True)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost/test")
    monkeypatch.setattr("app.demo_trading.psycopg.connect", lambda *args, **kwargs: connection)

    def fake_process(symbol, timeframe, market_data, allow_new_entries=True,
                     _connection=None, _queue_state=None):
        processed.append((symbol, timeframe, market_data["status"], allow_new_entries, _connection))
        market_data["demo_entry_diagnostics"] = {"status": "WAITING_FOR_SOURCE_MATCH"}

    monkeypatch.setattr("app.demo_trading.process_demo_market", fake_process)
    metrics = process_demo_quote_management_batch(_workspace_dispatch=False)

    assert [item[:4] for item in processed] == [
        ("BTCUSD", "5m", "OFFLINE", False),
        ("XAUUSD", "5m", "OFFLINE", False),
    ]
    assert all(item[4] is connection for item in processed)
    assert metrics["symbols"] == ["BTCUSD", "XAUUSD"]
    assert metrics["status"] == "MANAGED"


def test_demo_quote_management_batch_is_idle_without_open_or_pending_symbols(monkeypatch):
    from app.demo_trading import process_demo_quote_management_batch

    class FakeResult:
        def fetchall(self):
            return []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def execute(self, query, params=None):
            return FakeResult()

    monkeypatch.setattr("app.demo_trading.database_configured", lambda: True)
    monkeypatch.setenv("DATABASE_URL", "postgresql://test:test@localhost/test")
    monkeypatch.setattr("app.demo_trading.psycopg.connect", lambda *args, **kwargs: FakeConnection())
    metrics = process_demo_quote_management_batch(_workspace_dispatch=False)

    assert metrics["symbols"] == []
    assert metrics["status"] == "IDLE"
    assert metrics["duration_seconds"] >= 0


def test_demo_schema_initialization_runs_once_per_process(monkeypatch):
    import app.demo_trading as demo_trading

    calls = []
    monkeypatch.setattr(demo_trading, "database_configured", lambda: True)
    monkeypatch.setattr(
        demo_trading,
        "_initialize_demo_store_schema",
        lambda: calls.append("initialized"),
    )
    monkeypatch.setattr(demo_trading, "_DEMO_STORE_INITIALIZED", False)

    demo_trading.initialize_demo_store()
    demo_trading.initialize_demo_store()
    demo_trading.initialize_demo_store()

    assert calls == ["initialized"]


def test_v1_demo_and_trading_account_accept_scores_of_70_and_above() -> None:
    from pathlib import Path
    from app.signal_rules import MIN_ACTIONABLE_SIGNAL_SCORE, is_actionable_signal_score

    assert MIN_ACTIONABLE_SIGNAL_SCORE == 70.0
    assert not is_actionable_signal_score(69.99)
    assert is_actionable_signal_score(70)
    assert is_actionable_signal_score(70.0)
    assert is_actionable_signal_score(71)
    assert is_actionable_signal_score(80)
    assert is_actionable_signal_score(80.01)
    assert is_actionable_signal_score(100)
    for invalid in (None, True, False, "bad", float("nan"), float("inf")):
        assert not is_actionable_signal_score(invalid)

    source = (Path(__file__).parents[1] / "app" / "demo_trading.py").read_text(encoding="utf-8")
    manual = source[source.index("def take_demo_setup("):source.index("def close_demo_trade(")]
    queue = source[source.index("def _drain_demo_setup_queue("):source.index("def process_demo_market(")]
    assert 'is_actionable_signal_score(setup.get("confidence"))' in manual
    assert 'is_actionable_signal_score(queued.get("confidence"))' in queue
    assert "at least {MIN_ACTIONABLE_SIGNAL_SCORE:g}" in manual
    assert "at least {MIN_ACTIONABLE_SIGNAL_SCORE:g}" in queue
