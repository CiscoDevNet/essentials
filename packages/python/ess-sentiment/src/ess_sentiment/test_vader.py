"""Tests for the VADER engine and the module-level helpers."""

from __future__ import annotations

import pytest

from ess_sentiment import (
    SentimentLabel,
    VaderEngine,
    analyze,
    analyze_batch,
    get_engine,
)


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("Thanks so much, this is great!", SentimentLabel.POSITIVE),
        ("This is terrible and broken again.", SentimentLabel.NEGATIVE),
        ("The meeting is at 3pm in room 4.", SentimentLabel.NEUTRAL),
    ],
)
def test_labels_common_messages(text: str, label: SentimentLabel) -> None:
    assert analyze(text).label is label


def test_is_deterministic() -> None:
    text = "Not bad at all, but the build is still RED :("
    first = VaderEngine().analyze(text)
    second = VaderEngine().analyze(text)

    assert first == second


def test_result_fields_are_bounded() -> None:
    result = analyze("Ugh, the deploy failed. Again.")

    assert -1.0 <= result.compound <= 1.0
    assert result.engine == "vader"
    assert pytest.approx(1.0, abs=0.01) == (
        result.positive + result.neutral + result.negative
    )


def test_analyze_batch_preserves_order() -> None:
    results = analyze_batch(["great work", "awful outage"])

    assert [result.label for result in results] == [
        SentimentLabel.POSITIVE,
        SentimentLabel.NEGATIVE,
    ]


def test_to_dict_uses_plain_label_string() -> None:
    data = analyze("great").to_dict()

    assert data["label"] == "positive"
    assert type(data["label"]) is str


def test_get_engine_rejects_unknown_name() -> None:
    with pytest.raises(ValueError, match="nope"):
        get_engine("nope")
