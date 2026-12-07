"""Tests for label thresholds, the transformer fallback, and the CLI."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from click.testing import CliRunner

from ess_sentiment import EngineUnavailableError, SentimentLabel, label_for
from ess_sentiment.cli import cli
from ess_sentiment.transformer import TransformerEngine


@pytest.mark.parametrize(
    ("compound", "label"),
    [
        (0.05, SentimentLabel.POSITIVE),
        (0.0499, SentimentLabel.NEUTRAL),
        (0.0, SentimentLabel.NEUTRAL),
        (-0.0499, SentimentLabel.NEUTRAL),
        (-0.05, SentimentLabel.NEGATIVE),
    ],
)
def test_label_boundaries(compound: float, label: SentimentLabel) -> None:
    assert label_for(compound) is label


def test_transformer_without_extra_raises_unavailable() -> None:
    with (
        patch("importlib.import_module", side_effect=ImportError("no transformers")),
        pytest.raises(EngineUnavailableError, match="transformer"),
    ):
        TransformerEngine()


def test_cli_arguments_print_json_lines() -> None:
    result = CliRunner().invoke(cli, ["great work", "awful outage"])

    assert result.exit_code == 0
    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert [record["label"] for record in records] == ["positive", "negative"]
    assert set(records[0]) == {
        "id",
        "text",
        "label",
        "compound",
        "positive",
        "neutral",
        "negative",
        "engine",
    }
    assert records[0]["id"] is None


def test_cli_stdin_json_records_carry_id_through() -> None:
    stdin = (
        '{"id": "m1", "text": "thank you!"}\n{"id": "m2", "text": "this is broken"}\n'
    )
    result = CliRunner().invoke(cli, ["-"], input=stdin)

    records = [json.loads(line) for line in result.stdout.splitlines()]
    assert [(record["id"], record["label"]) for record in records] == [
        ("m1", "positive"),
        ("m2", "negative"),
    ]


def test_cli_plain_is_tab_separated() -> None:
    result = CliRunner().invoke(cli, ["--plain", "great work"])

    label, compound, text = result.stdout.rstrip("\n").split("\t")
    assert (label, text) == ("positive", "great work")
    assert float(compound) > 0


def test_cli_missing_text_is_usage_error() -> None:
    result = CliRunner().invoke(cli, [])

    assert result.exit_code == 2  # noqa: PLR2004 -- documented usage-error exit code
    assert result.stdout == ""


def test_cli_unavailable_engine_writes_json_error() -> None:
    with patch(
        "ess_sentiment.cli.get_engine",
        side_effect=EngineUnavailableError("needs the transformer extra"),
    ):
        result = CliRunner().invoke(cli, ["--engine", "transformer", "hi"])

    assert result.exit_code == 1
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "engine_unavailable"
    assert error["allowed"] == ["vader"]


def test_cli_help_has_examples() -> None:
    result = CliRunner().invoke(cli, ["--help"])

    assert "Examples:" in result.stdout
