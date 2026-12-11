import pytest

from app.push_notifications import _remote_trade_outcome_push_enabled


def test_remote_trade_outcome_push_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("TRADESIGHT_ENABLE_REMOTE_TRADE_OUTCOME_PUSH", raising=False)
    assert _remote_trade_outcome_push_enabled() is False


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_remote_trade_outcome_push_requires_explicit_truthy_opt_in(monkeypatch, value):
    monkeypatch.setenv("TRADESIGHT_ENABLE_REMOTE_TRADE_OUTCOME_PUSH", value)
    assert _remote_trade_outcome_push_enabled() is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "enabled"])
def test_remote_trade_outcome_push_rejects_unrecognized_or_false_values(monkeypatch, value):
    monkeypatch.setenv("TRADESIGHT_ENABLE_REMOTE_TRADE_OUTCOME_PUSH", value)
    assert _remote_trade_outcome_push_enabled() is False
