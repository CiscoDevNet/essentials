"""Deterministic, offline sentiment scoring for short messages."""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from functools import cache

from .engine import SentimentEngine, label_for
from .exceptions import EngineUnavailableError, SentimentError
from .models import SentimentLabel, SentimentResult
from .transformer import TransformerEngine
from .vader import VaderEngine

__version__ = "0.1.0"


class EngineName(StrEnum):
    """Engines selectable by name."""

    VADER = "vader"
    TRANSFORMER = "transformer"


@cache
def _shared_vader() -> VaderEngine:
    return VaderEngine()


def get_engine(name: str = EngineName.VADER) -> SentimentEngine:
    """Build an engine by name.

    Raises:
        EngineUnavailableError: The engine's optional dependencies are missing.
        ValueError: ``name`` is not an ``EngineName``.
    """
    match EngineName(name):
        case EngineName.VADER:
            return VaderEngine()
        case EngineName.TRANSFORMER:
            return TransformerEngine()


def _engine_or_default(engine: SentimentEngine | None) -> SentimentEngine:
    return engine if engine is not None else _shared_vader()


def analyze(text: str, engine: SentimentEngine | None = None) -> SentimentResult:
    """Score one text with ``engine``, or a shared VADER engine by default."""
    return _engine_or_default(engine).analyze(text)


def analyze_batch(
    texts: Iterable[str], engine: SentimentEngine | None = None
) -> list[SentimentResult]:
    """Score several texts, in order, with one engine."""
    resolved = _engine_or_default(engine)
    return [resolved.analyze(text) for text in texts]


__all__ = [
    "EngineName",
    "EngineUnavailableError",
    "SentimentEngine",
    "SentimentError",
    "SentimentLabel",
    "SentimentResult",
    "TransformerEngine",
    "VaderEngine",
    "analyze",
    "analyze_batch",
    "get_engine",
    "label_for",
]
