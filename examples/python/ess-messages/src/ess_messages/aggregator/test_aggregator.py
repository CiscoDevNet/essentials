# ruff: noqa: PLR2004 -- magic numbers in test assertions are expected literals
"""Tests for MessageAggregator -- mocks both clients."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from ess_messages.aggregator import FetchOptions, MessageAggregator
from ess_messages.normalize import activity_to_dict

_BASE_TIME = datetime(2026, 4, 10, 12, 0, 0, tzinfo=timezone.utc)


def _email_msg(subject="Test email", minutes_ago=10, preview=""):
    return {
        "id": f"email-{minutes_ago}",
        "conversation_id": "conv-1",
        "subject": subject,
        "sender_name": "Alice",
        "sender_address": "alice@example.com",
        "date": _BASE_TIME - timedelta(minutes=minutes_ago),
        "is_read": True,
        "preview": preview,
    }


def _webex_msg(text="Hello", minutes_ago=5, parent_id=None):
    return {
        "id": f"webex-{minutes_ago}",
        "room_id": "room-1",
        "parent_id": parent_id,
        "person_id": "user-1",
        "person_email": "bob@example.com",
        "text": text,
        "markdown": None,
        "created": _BASE_TIME - timedelta(minutes=minutes_ago),
    }


def _make_aggregator(emails=None, webex_msgs=None, rooms=None):
    outlook = MagicMock()
    outlook.list_messages.return_value = emails or []

    webex = MagicMock()
    webex.list_rooms.return_value = rooms or [{"id": "room-1", "title": "General"}]
    webex.get_room.return_value = {"title": "General"}
    webex.list_messages.return_value = webex_msgs or []

    return MessageAggregator(outlook_client=outlook, webex_client=webex)


class TestGetLatest:
    def test_merges_and_sorts_by_date(self):
        aggregator = _make_aggregator(
            emails=[_email_msg(minutes_ago=10)],
            webex_msgs=[_webex_msg(minutes_ago=5)],
        )
        results = aggregator.get_latest(FetchOptions(limit=10))

        assert len(results) == 2
        assert results[0]["source"] == "webex"
        assert results[1]["source"] == "email"

    def test_respects_limit(self):
        aggregator = _make_aggregator(
            emails=[_email_msg(minutes_ago=i + 1) for i in range(10)],
            webex_msgs=[_webex_msg(minutes_ago=i + 1) for i in range(10)],
        )
        results = aggregator.get_latest(FetchOptions(limit=5))

        assert len(results) == 5

    def test_email_only(self):
        aggregator = _make_aggregator(emails=[_email_msg()], webex_msgs=[_webex_msg()])
        results = aggregator.get_latest(email_only=True)

        assert len(results) == 1
        assert results[0]["source"] == "email"

    def test_webex_only(self):
        aggregator = _make_aggregator(emails=[_email_msg()], webex_msgs=[_webex_msg()])
        results = aggregator.get_latest(webex_only=True)

        assert len(results) == 1
        assert results[0]["source"] == "webex"

    def test_empty_sources(self):
        assert _make_aggregator().get_latest() == []


class TestWindow:
    def test_since_passes_to_both_clients(self):
        since = _BASE_TIME - timedelta(days=7)
        aggregator = _make_aggregator()
        aggregator.get_latest(FetchOptions(since=since))

        assert aggregator._outlook.list_messages.call_args.kwargs["since"] == since
        assert aggregator._webex.list_messages.call_args.kwargs["since"] == since

    def test_until_passes_to_both_clients(self):
        until = _BASE_TIME - timedelta(days=1)
        aggregator = _make_aggregator()
        aggregator.get_latest(FetchOptions(until=until))

        assert aggregator._outlook.list_messages.call_args.kwargs["until"] == until
        assert aggregator._webex.list_messages.call_args.kwargs["until"] == until

    def test_each_room_gets_the_full_limit(self):
        rooms = [{"id": f"room-{i}", "title": f"Room {i}"} for i in range(5)]
        aggregator = _make_aggregator(rooms=rooms)
        aggregator.fetch_webex(FetchOptions(limit=100))

        calls = aggregator._webex.list_messages.call_args_list
        assert len(calls) == 5
        assert {call.kwargs["max_results"] for call in calls} == {100}

    def test_reads_webex_max_rooms(self):
        aggregator = _make_aggregator()
        aggregator.fetch_webex(FetchOptions(webex_max_rooms=40))

        aggregator._webex.list_rooms.assert_called_once_with(max_results=40)

    def test_skips_rooms_idle_since_cutoff(self):
        since = _BASE_TIME - timedelta(days=7)
        rooms = [
            {"id": "active", "title": "A", "last_activity": _BASE_TIME},
            {"id": "idle", "title": "I", "last_activity": since - timedelta(days=1)},
        ]
        aggregator = _make_aggregator(rooms=rooms)
        aggregator.fetch_webex(FetchOptions(since=since))

        read = [call.args[0] for call in aggregator._webex.list_messages.call_args_list]
        assert read == ["active"]
        aggregator._webex.get_room.assert_not_called()


class TestNormalization:
    def test_email_produces_as2(self):
        aggregator = _make_aggregator(
            emails=[_email_msg(subject="Q1 Report", preview="Numbers attached")]
        )
        activity = aggregator.get_latest(FetchOptions(limit=1), email_only=True)[0]

        assert activity["source"] == "email"
        assert activity["actor"]["name"] == "Alice"
        assert activity["object"]["name"] == "Q1 Report"
        assert activity["object"]["content"] == "Numbers attached"
        assert activity["object"]["context"] == "conv-1"

    def test_webex_produces_as2_with_thread_context(self):
        aggregator = _make_aggregator(
            webex_msgs=[_webex_msg(text="Hey team", parent_id="root-1")]
        )
        activity = aggregator.get_latest(FetchOptions(limit=1), webex_only=True)[0]

        assert activity["source"] == "webex"
        assert activity["actor"]["name"] == "bob@example.com"
        assert activity["object"]["content"] == "Hey team"
        assert activity["object"]["context"] == "root-1"

    def test_webex_record_carries_room_id(self):
        rooms = [
            {"id": "room-a", "title": "Standup"},
            {"id": "room-b", "title": "Standup"},
        ]
        aggregator = _make_aggregator(webex_msgs=[_webex_msg()], rooms=rooms)
        records = [
            activity_to_dict(activity)
            for activity in aggregator.get_latest(FetchOptions(), webex_only=True)
        ]

        assert {record["room_id"] for record in records} == {"room-a", "room-b"}
        assert {record["object"]["name"] for record in records} == {"Standup"}

    def test_email_record_has_no_room_id(self):
        aggregator = _make_aggregator(emails=[_email_msg()])
        record = activity_to_dict(aggregator.get_latest(email_only=True)[0])

        assert "room_id" not in record

    def test_record_without_engine_has_null_sentiment(self):
        aggregator = _make_aggregator(webex_msgs=[_webex_msg()])
        record = activity_to_dict(aggregator.get_latest(webex_only=True)[0])

        assert record["sentiment"] is None
        assert record["published"] == "2026-04-10T11:55:00Z"

    def test_record_with_engine_has_label_and_compound(self):
        engine = MagicMock()
        engine.analyze.return_value = MagicMock(label="negative", compound=-0.6)
        aggregator = _make_aggregator(
            emails=[_email_msg(subject="Outage", preview="Prod is down")]
        )
        record = activity_to_dict(aggregator.get_latest(email_only=True)[0], engine)

        assert record["sentiment"] == {"label": "negative", "compound": -0.6}
        engine.analyze.assert_called_once_with("Outage. Prod is down")
