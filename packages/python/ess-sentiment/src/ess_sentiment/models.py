"""Result types for sentiment scoring."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import StrEnum


class SentimentLabel(StrEnum):
    """Coarse sentiment of a text."""

    POSITIVE = "positive"
    NEUTRAL = "neutral"
    NEGATIVE = "negative"


@dataclass(frozen=True)
class SentimentResult:
    """Sentiment of one text.

    Attributes:
        label: Coarse label derived from ``compound``.
        compound: Overall score from -1 (most negative) to 1 (most positive).
        positive: Share of the text scored positive, 0 to 1.
        neutral: Share of the text scored neutral, 0 to 1.
        negative: Share of the text scored negative, 0 to 1.
        engine: Name of the engine that produced the score.
    """

    label: SentimentLabel
    compound: float
    positive: float
    neutral: float
    negative: float
    engine: str

    def to_dict(self) -> dict[str, str | float]:
        """Plain dict with ``label`` as a string, for JSON output."""
        data = asdict(self)
        data["label"] = str(self.label)
        return data
