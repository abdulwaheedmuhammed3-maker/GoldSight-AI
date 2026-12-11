from app.main import (
    CONTEXT_TIMEFRAMES,
    _apply_required_timeframe_context,
    _apply_v1_trade_quality_gates,
)


def _candidate_results(*, aligned_trends=None, structure=True, sweep=True, confidence=84):
    aligned_trends = aligned_trends or {
        "1h": "BULLISH",
        "15m": "BULLISH",
        "5m": "BEARISH",
    }
    results = {
        "1h": {
            "candle_status": "LIVE",
            "signal": {"status": "NO SETUP", "side": "NO SETUP", "trend": aligned_trends["1h"]},
        },
        "15m": {
            "candle_status": "LIVE",
            "signal": {
                "status": "BUY",
                "side": "BUY",
                "trend": aligned_trends["15m"],
                "confidence": confidence,
                "entry": 4050.0,
                "stop_loss": 4040.0,
                "take_profits": [4060.0, 4070.0, 4080.0, 4090.0],
                "rr": [1.0, 2.0, 3.0, 4.0],
                "zone_reaction_evidence": {
                    "confirmed": True,
                    "rejection_confirmed": True,
                    "sweep_reclaim_confirmed": False,
                    "reason": "Completed candle rejected the demand/support zone.",
                },
                "structure_evidence": {
                    "bullish_bos": structure,
                    "bearish_bos": False,
                    "bullish_choch": False,
                    "bearish_choch": False,
                },
                "liquidity_sweep_evidence": {
                    "bullish": sweep,
                    "bearish": False,
                },
                "reasons": ["test setup"],
            },
        },
        "5m": {
            "candle_status": "LIVE",
            "signal": {"status": "NO SETUP", "side": "NO SETUP", "trend": aligned_trends["5m"]},
        },
    }
    context = {
        "1w": {"status": "LIVE", "trend": "BULLISH"},
        "4h": {"status": "LIVE", "trend": "BEARISH"},
    }
    return results, context


def test_v1_timeframe_alignment_is_context_only_not_an_entry_gate():
    results, context = _candidate_results()
    _apply_v1_trade_quality_gates(results, context)

    signal = results["15m"]["signal"]
    assert signal["status"] == "BUY"
    assert signal["timeframe_confluence"]["aligned_count"] == 3
    assert signal["timeframe_confluence"]["minimum_required"] == 0
    assert signal["timeframe_confluence"]["aligned_timeframes"] == ["1w", "1h", "15m"]
    assert signal["timeframe_confluence"]["required"] is False
    assert signal["timeframe_confluence"]["role"] == "CONTEXT_ONLY"
    assert signal["timeframe_confluence"]["passed"] is False  # 4H context disagrees; not a veto.
    diagnostics = signal["quality_gate_diagnostics"]
    assert diagnostics["passed"] is True
    alignment = diagnostics["checks"]["timeframe_alignment"]
    assert alignment["required"] is False
    assert alignment["role"] == "CONTEXT_ONLY"
    assert alignment["minimum_required"] == 0
    assert diagnostics["checks"]["liquidity_sweep"]["passed"] is True
    assert diagnostics["checks"]["structure_shift"]["passed"] is True
    assert diagnostics["checks"]["minimum_confidence"]["score"] == 84
    assert diagnostics["checks"]["minimum_confidence"]["minimum_required"] == 65
    assert diagnostics["checks"]["minimum_confidence"]["comparison_operator"] == ">="
    assert list(diagnostics["readings"]) == ["1w", "4h", "1h", "15m", "5m"]


def test_v1_setup_is_not_suppressed_when_only_two_timeframes_align():
    results, context = _candidate_results(
        aligned_trends={"1h": "BEARISH", "15m": "BULLISH", "5m": "BEARISH"}
    )
    _apply_v1_trade_quality_gates(results, context)

    signal = results["15m"]["signal"]
    assert signal["status"] == "BUY"
    assert signal["side"] == "BUY"
    assert signal["entry"] == 4050.0
    assert signal["timeframe_confluence"]["aligned_count"] == 2
    assert signal["timeframe_confluence"]["minimum_required"] == 0
    assert signal["timeframe_confluence"]["required"] is False
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["counted_as_aligned"] is True
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["status"] == "LIVE"
    assert signal["quality_gate_diagnostics"]["readings"]["1h"]["counted_as_aligned"] is False
    assert signal["pending_conditions"] == []
    diagnostics = signal["quality_gate_diagnostics"]
    assert diagnostics["passed"] is True
    assert diagnostics["checks"]["timeframe_alignment"]["required"] is False
    assert diagnostics["checks"]["timeframe_alignment"]["aligned_count"] == 2
    assert diagnostics["checks"]["liquidity_sweep"]["passed"] is True


def test_v1_setup_is_not_suppressed_when_no_timeframes_align():
    results, context = _candidate_results(
        aligned_trends={"1h": "BEARISH", "15m": "BEARISH", "5m": "BEARISH"}
    )
    context["1w"]["trend"] = "BEARISH"
    _apply_v1_trade_quality_gates(results, context)

    signal = results["15m"]["signal"]
    assert signal["status"] == "BUY"
    assert signal["side"] == "BUY"
    assert signal["entry"] == 4050.0
    assert signal["timeframe_confluence"]["aligned_count"] == 0
    assert signal["timeframe_confluence"]["minimum_required"] == 0
    assert signal["timeframe_confluence"]["required"] is False
    assert signal["timeframe_confluence"]["role"] == "CONTEXT_ONLY"
    assert signal["quality_gate_diagnostics"]["passed"] is True
    assert signal["quality_gate_diagnostics"]["blockers"] == []


def test_v1_gate_treats_sweep_and_structure_as_supporting_evidence():
    for structure, sweep in (
        (False, True),
        (True, False),
        (False, False),
    ):
        results, context = _candidate_results(structure=structure, sweep=sweep)
        _apply_v1_trade_quality_gates(results, context)

        signal = results["15m"]["signal"]
        assert signal["status"] == "BUY"
        assert signal["side"] == "BUY"
        assert signal["entry"] == 4050.0
        diagnostics = signal["quality_gate_diagnostics"]
        assert diagnostics["passed"] is True
        assert diagnostics["blockers"] == []
        assert diagnostics["checks"]["liquidity_sweep"]["passed"] is sweep
        assert diagnostics["checks"]["liquidity_sweep"]["required"] is False
        assert diagnostics["checks"]["liquidity_sweep"]["role"] == "SUPPORTING_EVIDENCE"
        assert diagnostics["checks"]["structure_shift"]["passed"] is structure
        assert diagnostics["checks"]["structure_shift"]["required"] is False
        assert diagnostics["checks"]["structure_shift"]["role"] == "SUPPORTING_EVIDENCE"


def test_v1_gate_still_requires_a_confirmed_zone_reaction():
    results, context = _candidate_results()
    signal = results["15m"]["signal"]
    signal["zone_reaction_evidence"]["confirmed"] = False
    _apply_v1_trade_quality_gates(results, context)

    assert signal["status"] == "NO SETUP"
    assert any("completed rejection or sweep-and-reclaim" in item for item in signal["pending_conditions"])
    zone_check = signal["quality_gate_diagnostics"]["checks"]["zone_reaction"]
    assert zone_check["required"] is True
    assert zone_check["passed"] is False


def test_score_80_setup_is_detected_but_not_eligible_for_trading_account():
    results, context = _candidate_results(confidence=80)
    _apply_v1_trade_quality_gates(results, context)
    signal = results["15m"]["signal"]
    assert signal["status"] == "BUY"
    assert signal["entry"] == 4050.0
    diagnostics = signal["quality_gate_diagnostics"]
    assert diagnostics["passed"] is True
    assert diagnostics["checks"]["minimum_confidence"]["passed"] is True
    assert diagnostics["checks"]["minimum_confidence"]["score"] == 80
    assert diagnostics["checks"]["minimum_confidence"]["minimum_required"] == 65
    assert diagnostics["checks"]["minimum_confidence"]["comparison_operator"] == ">="
    assert diagnostics["checks"]["trading_account_score"]["passed"] is False
    assert diagnostics["checks"]["trading_account_score"]["minimum_required"] == 80
    assert diagnostics["checks"]["trading_account_score"]["comparison_operator"] == ">"
    assert signal["trading_account_eligibility"]["passed"] is False


def test_v1_setup_gate_rejects_score_below_original_65_floor():
    results, context = _candidate_results(confidence=64.99)
    _apply_v1_trade_quality_gates(results, context)
    signal = results["15m"]["signal"]
    assert signal["status"] == "NO SETUP"
    assert any("at least 65" in item for item in signal["pending_conditions"])
    assert signal["quality_gate_diagnostics"]["checks"]["minimum_confidence"]["passed"] is False


def test_v1_gate_accepts_fractional_score_above_80():
    results, context = _candidate_results(confidence=80.5)
    _apply_v1_trade_quality_gates(results, context)
    signal = results["15m"]["signal"]
    assert signal["status"] == "BUY"
    assert signal["quality_gate_diagnostics"]["passed"] is True
    assert signal["quality_gate_diagnostics"]["checks"]["minimum_confidence"]["passed"] is True
    assert signal["trading_account_eligibility"]["passed"] is True


def test_v1_gate_does_not_count_stale_or_offline_timeframes():
    results, context = _candidate_results(
        aligned_trends={"1h": "BULLISH", "15m": "BULLISH", "5m": "BULLISH"}
    )
    context["1w"]["status"] = "STALE"
    results["1h"]["candle_status"] = "OFFLINE"
    _apply_v1_trade_quality_gates(results, context)
    signal = results["15m"]["signal"]
    assert signal["status"] == "BUY"
    assert signal["entry"] == 4050.0
    assert signal["timeframe_confluence"]["aligned_count"] == 2
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["counted_as_aligned"] is False
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["status"] == "STALE"
    assert signal["quality_gate_diagnostics"]["passed"] is True


def test_weekly_and_four_hour_counter_context_do_not_deduct_setup_score():
    signal = {"status": "SELL", "confidence": 74.5, "reasons": []}
    context = {
        "1M": {"status": "LIVE", "trend": "BULLISH"},
        "1w": {"status": "LIVE", "trend": "BULLISH"},
        "1d": {"status": "LIVE", "trend": "BULLISH"},
        "4h": {"status": "LIVE", "trend": "BULLISH"},
    }

    result = _apply_required_timeframe_context(
        signal, CONTEXT_TIMEFRAMES, context, timeframe="15m"
    )

    assert result["confidence"] == 74.5
    assert result["timeframe_confluence"]["passed"] is False
    assert any("1w context is BULLISH" in reason for reason in result["reasons"])
    assert any("4h context is BULLISH" in reason for reason in result["reasons"])
