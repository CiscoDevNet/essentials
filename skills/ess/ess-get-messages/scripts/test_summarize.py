"""Tests for the ess-get-messages digest builder."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from summarize import InputError, build_digest, read_activities, run  # noqa: E402


def _activity(  # noqa: PLR0913 -- test factory mirrors the record's fields
    *,
    source: str = "webex",
    sender: str = "bob@example.com",
    title: str = "General",
    content: str = "Hi",
    published: str = "2026-11-30T12:00:00Z",
    context: str | None = None,
    compound: float | None = None,
    room_id: str | None = None,
) -> dict:
    obj = {"type": "Note", "name": title, "content": content, "published": published}
    if context:
        obj["context"] = context
    record = {
        "type": "Create",
        "actor": {"type": "Person", "name": sender, "id": f"mailto:{sender}"},
        "object": obj,
        "published": published,
        "source": source,
        "sentiment": None if compound is None else {"label": "x", "compound": compound},
    }
    if room_id:
        record["room_id"] = room_id
    return record


def test_groups_webex_by_space_and_email_by_conversation() -> None:
    records = [
        _activity(title="General", published="2026-11-30T12:00:00Z"),
        _activity(title="General", published="2026-11-30T12:05:00Z"),
        _activity(source="email", title="Q1", context="conv-1"),
        _activity(source="email", title="RE: Q1", context="conv-1"),
    ]
    digest = build_digest(records, set())

    counts = {
        summary["conversation_id"]: summary["message_count"] for summary in digest
    }
    assert counts == {"webex:General": 2, "email:conv-1": 2}


def test_webex_spaces_with_the_same_title_stay_separate_by_room_id() -> None:
    records = [
        _activity(title="Standup", room_id="room-a"),
        _activity(title="Standup", room_id="room-b"),
        _activity(title="Standup", room_id="room-b"),
    ]
    counts = {
        summary["conversation_id"]: summary["message_count"]
        for summary in build_digest(records, set())
    }

    assert counts == {"webex:room-a": 1, "webex:room-b": 2}


def test_webex_without_room_id_falls_back_to_title() -> None:
    [summary] = build_digest([_activity(title="Legacy")], set())

    assert summary["conversation_id"] == "webex:Legacy"


@pytest.mark.parametrize(
    ("question_at", "reply_at", "reply_is_last"),
    [
        # As strings "…00Z" sorts after "…00.500Z", but 12:00:00 precedes 12:00:00.5.
        ("2026-11-30T12:00:00.500Z", "2026-11-30T12:00:01Z", True),
        ("2026-11-30T12:00:00Z", "2026-11-30T12:00:00.500Z", True),
        ("2026-11-30T12:00:00.500Z", "2026-11-30T12:00:00Z", False),
    ],
)
def test_fractional_seconds_order_by_time_not_string(
    question_at: str, reply_at: str, reply_is_last: bool
) -> None:
    records = [
        _activity(content="Can you review?", published=question_at),
        _activity(sender="ada@example.com", content="Sure.", published=reply_at),
    ]
    [summary] = build_digest(records, {"ada@example.com"})

    assert summary["last_from_me"] is reply_is_last
    assert summary["last_at"] == (reply_at if reply_is_last else question_at)


def test_digest_orders_conversations_by_parsed_last_at() -> None:
    records = [
        _activity(title="A", published="2026-11-30T12:00:00Z"),
        _activity(title="B", published="2026-11-30T12:00:00.500Z"),
    ]
    digest = build_digest(records, set())

    assert [summary["title"] for summary in digest] == ["B", "A"]


def test_email_without_context_groups_by_subject_ignoring_reply_prefix() -> None:
    records = [
        _activity(source="email", title="Budget"),
        _activity(source="email", title="Re: FW: Budget"),
    ]

    assert len(build_digest(records, set())) == 1


def test_buckets_and_order() -> None:
    records = [
        _activity(
            title="FYI",
            content="Shipped.",
            published="2026-11-30T15:00:00Z",
            compound=0.4,
        ),
        _activity(
            title="Angry",
            content="This is broken.",
            published="2026-11-30T14:00:00Z",
            compound=-0.7,
        ),
        _activity(
            title="Ask",
            content="Can you review?",
            published="2026-11-30T13:00:00Z",
            compound=0.0,
        ),
    ]
    digest = build_digest(records, set())

    assert [(s["title"], s["bucket"]) for s in digest] == [
        ("Ask", "needs_reply"),
        ("Angry", "negative"),
        ("FYI", "fyi"),
    ]
    assert digest[1]["most_negative_preview"] == "This is broken."


def test_one_harsh_message_in_a_busy_positive_space_is_not_negative() -> None:
    records = [
        _activity(
            content="Thanks!", published=f"2026-11-30T12:{minute:02}:00Z", compound=0.6
        )
        for minute in range(9)
    ]
    records.append(
        _activity(content="Ugh.", published="2026-11-30T12:59:00Z", compound=-0.8)
    )
    [summary] = build_digest(records, set())

    assert summary["bucket"] == "fyi"
    assert summary["sentiment"]["strongly_negative"] == 1


def test_question_answered_by_me_does_not_need_reply() -> None:
    records = [
        _activity(content="Can you review?", published="2026-11-30T12:00:00Z"),
        _activity(
            sender="ada@example.com",
            content="Sure, which PR?",
            published="2026-11-30T12:05:00Z",
        ),
    ]
    [summary] = build_digest(records, {"ada@example.com"})

    assert summary["last_from_me"] is True
    assert summary["bucket"] == "fyi"


def test_without_sentiment_fields_are_null() -> None:
    [summary] = build_digest([_activity()], set())

    assert summary["sentiment"] is None
    assert summary["most_negative_preview"] is None
    assert summary["last_from_me"] is None


def test_malformed_line_is_input_error_with_line_number() -> None:
    with pytest.raises(InputError, match="line 2"):
        read_activities(io.StringIO('{"source": "webex", "object": {}}\n{"source":\n'))


def test_run_file_prints_json_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "messages.jsonl"
    path.write_text(
        "\n".join(json.dumps(_activity(title=t)) for t in ("A", "B")) + "\n"
    )

    assert run([str(path), "--json"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert {json.loads(line)["title"] for line in lines} == {"A", "B"}


def test_run_bad_input_exits_2_with_json_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text("not json\n")

    assert run([str(path), "--json"]) == 2  # noqa: PLR2004 -- documented usage-error exit code
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["code"] == "invalid_input"


def test_run_plain_is_tab_separated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "messages.jsonl"
    path.write_text(json.dumps(_activity(title="General", compound=0.5)) + "\n")

    run([str(path), "--plain"])
    fields = capsys.readouterr().out.rstrip("\n").split("\t")
    assert fields[:4] == ["fyi", "webex", "General", "1"]
    assert fields[5] == "+0.50"


def test_help_has_examples(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        run(["--help"])

    assert "examples:" in capsys.readouterr().out
