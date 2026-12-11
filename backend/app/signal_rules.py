"""Shared scoring rules for V1 confirmed-signal demo eligibility."""
from __future__ import annotations

import math
from typing import Any

# Both V1 Demo Trading and the V1 Trading Account accept scores of 70 and above.
MIN_ACTIONABLE_SIGNAL_SCORE = 70.0


def is_actionable_signal_score(value: Any) -> bool:
    """Return True only for a finite numeric score at or above the V1 entry floor."""
    if isinstance(value, bool):
        return False
    try:
        score = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(score) and score >= MIN_ACTIONABLE_SIGNAL_SCORE
