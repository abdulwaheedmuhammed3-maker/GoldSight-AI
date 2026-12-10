"""Shared scoring rules for V1 confirmed-signal demo eligibility."""
from __future__ import annotations

import math
from typing import Any

# The signal must score strictly above this floor; 80.0 itself is not eligible.
MIN_ACTIONABLE_SIGNAL_SCORE = 80.0


def is_actionable_signal_score(value: Any) -> bool:
    """Return True only for a finite numeric score strictly above the V1 floor."""
    if isinstance(value, bool):
        return False
    try:
        score = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return math.isfinite(score) and score > MIN_ACTIONABLE_SIGNAL_SCORE
