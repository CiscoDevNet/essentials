"""VADER engine: lexicon-based, offline, and deterministic."""

from __future__ import annotations

from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

from .engine import label_for
from .models import SentimentResult


class VaderEngine:
    """Score text with VADER, tuned for short informal text such as chat messages.

    Handles emoji, capitalization used for emphasis, and negation. Weak on
    sarcasm and long-form prose.
    """

    name = "vader"

    def __init__(self) -> None:
        self._analyzer = SentimentIntensityAnalyzer()

    def analyze(self, text: str) -> SentimentResult:
        """Score one text."""
        scores = self._analyzer.polarity_scores(text)
        compound = float(scores["compound"])
        return SentimentResult(
            label=label_for(compound),
            compound=compound,
            positive=float(scores["pos"]),
            neutral=float(scores["neu"]),
            negative=float(scores["neg"]),
            engine=self.name,
        )
