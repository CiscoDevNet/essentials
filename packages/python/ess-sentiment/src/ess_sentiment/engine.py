"""The interface every sentiment backend implements."""

from __future__ import annotations

from typing import Protocol

from .models import SentimentLabel, SentimentResult

# VADER's documented cutoffs for the compound score.
_POSITIVE_THRESHOLD = 0.05
_NEGATIVE_THRESHOLD = -0.05


class SentimentEngine(Protocol):
    """A backend that scores text. Implementations must be deterministic."""

    name: str

    def analyze(self, text: str) -> SentimentResult:
        """Score one text."""
        ...


def label_for(compound: float) -> SentimentLabel:
    """Map a compound score to a label using VADER's thresholds."""
    if compound >= _POSITIVE_THRESHOLD:
        return SentimentLabel.POSITIVE
    if compound <= _NEGATIVE_THRESHOLD:
        return SentimentLabel.NEGATIVE
    return SentimentLabel.NEUTRAL
