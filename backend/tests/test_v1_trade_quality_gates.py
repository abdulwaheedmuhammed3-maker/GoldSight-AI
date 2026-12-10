from app.main import _apply_v1_trade_quality_gates


def _candidate_results(*, aligned_trends=None, structure=True, sweep=True, confidence=72):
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


def test_v1_gate_requires_three_of_five_fresh_timeframes_and_structure_liquidity():
    results, context = _candidate_results()
    _apply_v1_trade_quality_gates(results, context)

    signal = results["15m"]["signal"]
    assert signal["status"] == "BUY"
    assert signal["timeframe_confluence"]["aligned_count"] == 3
    assert signal["timeframe_confluence"]["minimum_required"] == 3
    assert signal["timeframe_confluence"]["aligned_timeframes"] == ["1w", "1h", "15m"]
    assert signal["timeframe_confluence"]["passed"] is True
    diagnostics = signal["quality_gate_diagnostics"]
    assert diagnostics["passed"] is True
    assert diagnostics["checks"]["timeframe_alignment"]["passed"] is True
    assert diagnostics["checks"]["liquidity_sweep"]["passed"] is True
    assert diagnostics["checks"]["structure_shift"]["passed"] is True
    assert diagnostics["checks"]["minimum_confidence"]["score"] == 72


def test_v1_gate_suppresses_setup_when_only_two_timeframes_align():
    results, context = _candidate_results(
        aligned_trends={"1h": "BEARISH", "15m": "BULLISH", "5m": "BEARISH"}
    )
    _apply_v1_trade_quality_gates(results, context)

    signal = results["15m"]["signal"]
    assert signal["status"] == "NO SETUP"
    assert signal["side"] == "NO SETUP"
    assert signal["candidate_side"] == "BUY"
    assert signal["entry"] is None
    assert signal["timeframe_confluence"]["aligned_count"] == 2
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["counted_as_aligned"] is True
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["status"] == "LIVE"
    assert signal["quality_gate_diagnostics"]["readings"]["1h"]["counted_as_aligned"] is False
    assert signal["timeframe_confluence"]["passed"] is False
    assert any("at least 3" in item for item in signal["pending_conditions"])
    diagnostics = signal["quality_gate_diagnostics"]
    assert diagnostics["passed"] is False
    assert diagnostics["checks"]["timeframe_alignment"]["passed"] is False
    assert diagnostics["checks"]["timeframe_alignment"]["aligned_count"] == 2
    assert diagnostics["checks"]["liquidity_sweep"]["passed"] is True


def test_v1_gate_requires_directional_liquidity_sweep_and_bos_or_choch():
    for structure, sweep, expected_text in (
        (False, True, "BOS or CHoCH"),
        (True, False, "liquidity sweep"),
    ):
        results, context = _candidate_results(structure=structure, sweep=sweep)
        _apply_v1_trade_quality_gates(results, context)
        signal = results["15m"]["signal"]
        assert signal["status"] == "NO SETUP"
        assert any(expected_text in item for item in signal["pending_conditions"])
        diagnostics = signal["quality_gate_diagnostics"]
        if expected_text == "BOS or CHoCH":
            assert diagnostics["checks"]["structure_shift"]["passed"] is False
            assert diagnostics["checks"]["liquidity_sweep"]["passed"] is True
        else:
            assert diagnostics["checks"]["structure_shift"]["passed"] is True
            assert diagnostics["checks"]["liquidity_sweep"]["passed"] is False


def test_v1_gate_rejects_rule_alignment_score_below_minimum():
    results, context = _candidate_results(confidence=64)
    _apply_v1_trade_quality_gates(results, context)
    signal = results["15m"]["signal"]
    assert signal["status"] == "NO SETUP"
    assert any("minimum required score of 65" in item for item in signal["pending_conditions"])
    diagnostics = signal["quality_gate_diagnostics"]
    assert diagnostics["checks"]["minimum_confidence"]["passed"] is False
    assert diagnostics["checks"]["minimum_confidence"]["score"] == 64


def test_v1_gate_does_not_count_stale_or_offline_timeframes():
    results, context = _candidate_results(
        aligned_trends={"1h": "BULLISH", "15m": "BULLISH", "5m": "BULLISH"}
    )
    context["1w"]["status"] = "STALE"
    results["1h"]["candle_status"] = "OFFLINE"
    _apply_v1_trade_quality_gates(results, context)
    signal = results["15m"]["signal"]
    assert signal["status"] == "NO SETUP"
    assert signal["timeframe_confluence"]["aligned_count"] == 2
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["counted_as_aligned"] is False
    assert signal["quality_gate_diagnostics"]["readings"]["1w"]["status"] == "STALE"
