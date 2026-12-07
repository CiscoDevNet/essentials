"""Fetch and merge messages from email and Webex into AS2 activities."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from activitystreams2 import Create

from ..normalize import normalize_email, normalize_webex, sort_key


@dataclass(frozen=True)
class FetchOptions:
    """What to fetch from each source.

    Attributes:
        limit: Maximum activities per source, and in the merged result.
        since: Only messages at or after this time; None for no lower bound.
        until: Only messages before this time; None for no upper bound.
        webex_room_ids: Rooms to read; None for the most recently active rooms.
        webex_max_rooms: How many recently active rooms to read when
            ``webex_room_ids`` is None.
    """

    limit: int = 25
    since: datetime | None = None
    until: datetime | None = None
    webex_room_ids: list[str] | None = None
    webex_max_rooms: int = 25


def merge(activities: Iterable[Create], limit: int) -> list[Create]:
    """Sort activities newest first and keep at most ``limit``."""
    return sorted(activities, key=sort_key, reverse=True)[:limit]


class MessageAggregator:
    """Aggregates messages from Outlook and Webex clients."""

    def __init__(self, outlook_client=None, webex_client=None) -> None:
        self._outlook = outlook_client
        self._webex = webex_client

    def get_latest(
        self,
        options: FetchOptions | None = None,
        *,
        email_only: bool = False,
        webex_only: bool = False,
    ) -> list[Create]:
        """Fetch, normalize, merge, and sort messages from every configured source.

        Returns up to ``options.limit`` AS2 Create activities, newest first.
        Raises whatever the first failing source raises.
        """
        options = options or FetchOptions()
        activities: list[Create] = []
        if not webex_only and self._outlook:
            activities.extend(self.fetch_emails(options))
        if not email_only and self._webex:
            activities.extend(self.fetch_webex(options))
        return merge(activities, options.limit)

    def fetch_emails(self, options: FetchOptions) -> list[Create]:
        """Fetch inbox messages as AS2 activities."""
        messages = self._outlook.list_messages(
            limit=options.limit, since=options.since, until=options.until
        )
        return [normalize_email(msg) for msg in messages]

    def fetch_webex(self, options: FetchOptions) -> list[Create]:
        """Fetch Webex messages as AS2 activities.

        Each room may contribute up to ``options.limit`` messages, so one busy
        room cannot crowd out the others before the merge.
        """
        rooms = self._resolve_rooms(options)
        activities: list[Create] = []
        for room_id, room_title in rooms:
            messages = self._webex.list_messages(
                room_id,
                max_results=options.limit,
                since=options.since,
                until=options.until,
            )
            activities.extend(
                normalize_webex(msg, room_title, room_id) for msg in messages
            )
        return activities

    def _resolve_rooms(self, options: FetchOptions) -> list[tuple[str, str]]:
        if options.webex_room_ids is not None:
            return [
                (room_id, self._webex.get_room(room_id).get("title", ""))
                for room_id in options.webex_room_ids
            ]
        rooms = self._webex.list_rooms(max_results=options.webex_max_rooms)
        if options.since is not None:
            rooms = [
                room
                for room in rooms
                if room.get("last_activity") is None
                or room["last_activity"] >= options.since
            ]
        return [(room["id"], room.get("title", "")) for room in rooms]
