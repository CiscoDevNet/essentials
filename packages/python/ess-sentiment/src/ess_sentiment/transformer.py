"""Transformer engine: more accurate on nuance, but needs the ``transformer`` extra."""

from __future__ import annotations

import importlib
from typing import Any

from .engine import label_for
from .exceptions import EngineUnavailableError
from .models import SentimentResult

DEFAULT_MODEL = "cardiffnlp/twitter-roberta-base-sentiment-latest"

# Truncate long inputs to the model's context instead of failing on them.
_MAX_TOKENS = 512


class TransformerEngine:
    """Score text with a Hugging Face sentiment model.

    The model is downloaded on first use and cached by ``transformers``.
    Inference runs locally with sampling disabled, so scores are repeatable
    on the same model, library versions, and hardware.

    Raises:
        EngineUnavailableError: ``transformers`` or ``torch`` is not installed.
    """

    name = "transformer"

    def __init__(self, model: str = DEFAULT_MODEL) -> None:
        try:
            transformers = importlib.import_module("transformers")
        except ImportError as exc:
            msg = (
                "The transformer engine needs the 'transformer' extra: "
                "ess-sentiment[transformer]"
            )
            raise EngineUnavailableError(msg) from exc
        self._pipeline: Any = transformers.pipeline(
            "sentiment-analysis",
            model=model,
            top_k=None,
            truncation=True,
            max_length=_MAX_TOKENS,
        )

    def analyze(self, text: str) -> SentimentResult:
        """Score one text."""
        scores = {
            item["label"].lower(): float(item["score"])
            for item in self._pipeline(text)[0]
        }
        positive = scores.get("positive", 0.0)
        negative = scores.get("negative", 0.0)
        compound = positive - negative
        return SentimentResult(
            label=label_for(compound),
            compound=compound,
            positive=positive,
            neutral=scores.get("neutral", 0.0),
            negative=negative,
            engine=self.name,
        )
