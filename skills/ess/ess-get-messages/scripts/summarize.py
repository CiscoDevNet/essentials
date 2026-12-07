#!/usr/bin/env python3
"""Group ess-messages output into conversations and bucket them for a catch-up digest.

Reads Activity Streams 2.0 JSON Lines (one Create activity per line, as printed
by ``ess-messages``) and prints one record per conversation: an email thread,
or a Webex space or direct conversation. Each record carries counts,
participants, time range, sentiment aggregates, the latest message, and a
bucket: ``needs_reply``, ``negative``, or ``fyi``. Sorted by bucket, then most
recent first.

Exit codes: 0 success, 1 failure, 2 usage error (including malformed input).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, TextIO

_MIN_TS = datetime.min.replace(tzinfo=timezone.utc)
_NEGATIVE_MEAN = -0.05
_STRONGLY_NEGATIVE = -0.5
_STRONGLY_NEGATIVE_SHARE = 0.2
_PREVIEW_CHARS = 200
_BUCKET_ORDER = {"needs_reply": 0, "negative": 1, "fyi": 2}
_REPLY_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw)\s*:\s*)+", re.IGNORECASE)

_EXAMPLES = """\
examples:
  ess-messages --since 7d --sentiment | python3 scripts/summarize.py -
  python3 scripts/summarize.py messages.jsonl --me ada@example.com
  python3 scripts/summarize.py messages.jsonl | jq -c 'select(.bucket == "needs_reply")'
  python3 scripts/summarize.py --plain messages.jsonl | head -20
"""


class InputError(Exception):
    """The input is not ess-messages JSON Lines."""


@dataclass
class _Message:
    sender: str
    sender_id: str
    published: str
    content: str
    compound: float | None


@dataclass
class _Conversation:
    key: str
    source: str
    title: str
    messages: list[_Message] = field(default_factory=list)


def _preview(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _PREVIEW_CHARS else text[: _PREVIEW_CHARS - 3] + "..."


def _conversation_key(record: dict[str, Any]) -> tuple[str, str]:
    """Email groups by Outlook conversation; Webex by space or direct conversation."""
    source = record.get("source", "")
    obj = record.get("object", {})
    title = obj.get("name") or ""
    if source == "email":
        thread = obj.get("context") or _REPLY_PREFIX.sub("", title).strip().lower()
        return f"email:{thread}", title
    # Titles are not unique across Webex spaces; prefer the room id when present.
    return f"{source}:{record.get('room_id') or title}", title


def _parse_ts(value: str) -> datetime:
    """Parse an ISO 8601 timestamp to an aware datetime for ordering.

    Naive values count as UTC; empty or invalid values sort first.
    """
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return _MIN_TS
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def read_activities(stream: TextIO) -> list[dict[str, Any]]:
    """Parse JSON Lines, skipping blank lines.

    Raises:
        InputError: A line is not a JSON object with ``source`` and ``object``.
    """
    records = []
    for number, raw in enumerate(stream, start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            msg = f"line {number} is not valid JSON: {exc.msg}"
            raise InputError(msg) from exc
        if (
            not isinstance(record, dict)
            or "object" not in record
            or "source" not in record
        ):
            msg = f"line {number} lacks the 'source' and 'object' keys of ess-messages"
            raise InputError(msg)
        records.append(record)
    return records


def group(records: list[dict[str, Any]]) -> list[_Conversation]:
    """Group activities into conversations, preserving first-seen order."""
    conversations: dict[str, _Conversation] = {}
    for record in records:
        key, title = _conversation_key(record)
        conversation = conversations.setdefault(
            key, _Conversation(key=key, source=record["source"], title=title)
        )
        actor = record.get("actor", {})
        sentiment = record.get("sentiment") or {}
        conversation.messages.append(
            _Message(
                sender=actor.get("name") or actor.get("id", ""),
                sender_id=(actor.get("id") or "").removeprefix("mailto:").lower(),
                published=record.get("published", ""),
                content=record.get("object", {}).get("content") or "",
                compound=sentiment.get("compound"),
            )
        )
    return list(conversations.values())


def _sentiment_summary(messages: list[_Message]) -> dict[str, Any] | None:
    scores = [message.compound for message in messages if message.compound is not None]
    if not scores:
        return None
    return {
        "scored": len(scores),
        "positive": sum(score >= -_NEGATIVE_MEAN for score in scores),
        "neutral": sum(_NEGATIVE_MEAN < score < -_NEGATIVE_MEAN for score in scores),
        "negative": sum(score <= _NEGATIVE_MEAN for score in scores),
        "strongly_negative": sum(score <= _STRONGLY_NEGATIVE for score in scores),
        "mean_compound": round(sum(scores) / len(scores), 4),
        "min_compound": min(scores),
    }


def summarize(conversation: _Conversation, me: set[str]) -> dict[str, Any]:
    """Build one conversation record with its bucket."""
    messages = sorted(
        conversation.messages, key=lambda message: _parse_ts(message.published)
    )
    last = messages[-1]
    last_from_me = (last.sender_id in me) if me else None
    has_open_question = "?" in last.content and last_from_me is not True
    sentiment = _sentiment_summary(messages)
    most_negative = min(
        (message for message in messages if message.compound is not None),
        key=lambda message: message.compound,
        default=None,
    )

    is_negative = sentiment is not None and (
        sentiment["mean_compound"] <= _NEGATIVE_MEAN
        or sentiment["strongly_negative"]
        >= _STRONGLY_NEGATIVE_SHARE * sentiment["scored"]
    )
    if has_open_question:
        bucket = "needs_reply"
    elif is_negative:
        bucket = "negative"
    else:
        bucket = "fyi"

    participants = Counter(message.sender for message in messages)
    return {
        "conversation_id": conversation.key,
        "bucket": bucket,
        "source": conversation.source,
        "title": conversation.title,
        "message_count": len(messages),
        "participants": [name for name, _ in participants.most_common()],
        "first_at": messages[0].published,
        "last_at": last.published,
        "last_sender": last.sender,
        "last_from_me": last_from_me,
        "has_open_question": has_open_question,
        "last_message_preview": _preview(last.content),
        "most_negative_preview": (
            _preview(most_negative.content)
            if most_negative is not None and most_negative.compound <= _NEGATIVE_MEAN
            else None
        ),
        "sentiment": sentiment,
    }


def build_digest(records: list[dict[str, Any]], me: set[str]) -> list[dict[str, Any]]:
    """Summarize and sort conversations: bucket order, then newest first."""
    summaries = [summarize(conversation, me) for conversation in group(records)]
    summaries.sort(key=lambda summary: _parse_ts(summary["last_at"]), reverse=True)
    summaries.sort(key=lambda summary: _BUCKET_ORDER[summary["bucket"]])
    return summaries


def _plain_line(summary: dict[str, Any]) -> str:
    sentiment = summary["sentiment"]
    mean = "" if sentiment is None else f"{sentiment['mean_compound']:+.2f}"
    fields = [
        summary["bucket"],
        summary["source"],
        summary["title"],
        str(summary["message_count"]),
        summary["last_at"],
        mean,
        summary["last_sender"],
    ]
    return "\t".join(" ".join(str(value).split()) for value in fields)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        epilog=_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", help="ess-messages JSON Lines file, or - for stdin.")
    parser.add_argument(
        "--me",
        action="append",
        default=[],
        metavar="EMAIL",
        help="Your address; repeat for aliases. Marks conversations you answered last.",
    )
    parser.add_argument("--limit", type=int, help="Print at most N conversations.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--json", action="store_true", help="Print JSON Lines, even on a terminal."
    )
    mode.add_argument(
        "--plain",
        action="store_true",
        help="Print tab-separated text, even when piped.",
    )
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be at least 1")
    if args.file == "-" and sys.stdin.isatty():
        parser.error("stdin is a terminal; pipe ess-messages output in, or pass a file")
    return args


def _fail(message: str, code: str, exit_code: int, *, as_json: bool) -> int:
    if as_json:
        error = {"code": code, "message": message, "hint": None, "allowed": None}
        print(json.dumps({"error": error}), file=sys.stderr)
    else:
        print(f"Error: {message}", file=sys.stderr)
    return exit_code


def run(argv: list[str] | None = None) -> int:
    """Entry point without process-level handling; returns the exit code."""
    args = _parse_args(argv)
    as_json = args.json or (not args.plain and not sys.stdout.isatty())
    try:
        if args.file == "-":
            records = read_activities(sys.stdin)
        else:
            with open(args.file, encoding="utf-8") as stream:
                records = read_activities(stream)
    except InputError as exc:
        return _fail(str(exc), "invalid_input", 2, as_json=as_json)
    except OSError as exc:
        return _fail(str(exc), "unreadable_input", 1, as_json=as_json)

    me = {address.strip().lower() for address in args.me}
    digest = build_digest(records, me)[: args.limit]
    for summary in digest:
        print(
            json.dumps(summary, ensure_ascii=False) if as_json else _plain_line(summary)
        )
    return 0


def main() -> None:
    try:
        exit_code = run()
        sys.stdout.flush()
    except BrokenPipeError:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        exit_code = 1
    except KeyboardInterrupt:
        exit_code = 130
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
