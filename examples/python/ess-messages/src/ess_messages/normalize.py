"""Normalize email and Webex messages to Activity Streams 2.0."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from activitystreams2 import Create, Note, Person
from ess_sentiment import SentimentEngine

# activitystreams2 accepts custom keys only as IRIs. It serializes this one as
# ``roomId`` plus an extra ``@context`` term; activity_to_dict maps it back.
_ROOM_ID_IRI = "https://example.com/ns/ess#room_id"


def _ensure_datetime(value: object) -> datetime:
    """Coerce a value to a timezone-aware datetime."""
    if isinstance(value, str) and value:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return datetime.min.replace(tzinfo=timezone.utc)


def _set_if_present(note: Note, key: str, value: object) -> None:
    """Set an optional AS2 property; the library rejects None."""
    if value:
        note[key] = value


def normalize_email(msg: dict) -> Create:
    """Convert an Outlook GraphClient message dict to an AS2 Create activity.

    The note's ``context`` is the Outlook conversation ID, so replies in one
    thread share it.
    """
    actor = Person(name=msg.get("sender_name", ""))
    actor["id"] = f"mailto:{msg.get('sender_address', '')}"

    subject = msg.get("subject", "")
    note = Note(content=msg.get("preview") or subject)
    _set_if_present(note, "id", msg.get("id"))
    note["name"] = subject
    _set_if_present(note, "context", msg.get("conversation_id"))
    note["published"] = _ensure_datetime(msg.get("date"))

    activity = Create(actor=actor, object=note)
    activity["published"] = note["published"]
    activity["source"] = "email"
    return activity


def normalize_webex(msg: dict, room_title: str = "", room_id: str = "") -> Create:
    """Convert a Webex WebexClient message dict to an AS2 Create activity.

    The note's ``context`` is the thread's root message ID (the message
    itself when it starts a thread), so a thread's replies share it. The
    activity's ``room_id`` identifies the space, since titles are not unique.
    """
    sender = msg.get("person_email", "")
    actor = Person(name=sender)
    actor["id"] = f"mailto:{sender}"

    note = Note(content=msg.get("text", "") or msg.get("markdown", "") or "")
    _set_if_present(note, "id", msg.get("id"))
    note["name"] = room_title
    _set_if_present(note, "context", msg.get("parent_id") or msg.get("id"))
    note["published"] = _ensure_datetime(msg.get("created"))

    activity = Create(actor=actor, object=note)
    activity["published"] = note["published"]
    activity["source"] = "webex"
    if room_id:
        activity[_ROOM_ID_IRI] = room_id
    return activity


def _utc_z(value: str) -> str:
    return value.replace("+00:00", "Z")


def activity_to_dict(
    activity: Create, engine: SentimentEngine | None = None
) -> dict[str, Any]:
    """Serialize an AS2 activity to a plain dict, with an optional sentiment score.

    The ``sentiment`` key is always present: ``{"label", "compound"}`` when
    ``engine`` is given, else None. Email is scored on its subject and
    preview together; Webex on its text. Timestamps end in ``Z``.
    """
    record = json.loads(str(activity))
    if "roomId" in record:
        record["room_id"] = record.pop("roomId")
        record["@context"] = activity.CONTEXT
    record["published"] = _utc_z(record["published"])
    obj = record["object"]
    if "published" in obj:
        obj["published"] = _utc_z(obj["published"])

    record["sentiment"] = None
    if engine is not None:
        content = obj.get("content") or ""
        subject = obj.get("name") or ""
        is_email_with_preview = record.get("source") == "email" and subject != content
        text = f"{subject}. {content}" if is_email_with_preview else content
        result = engine.analyze(text)
        record["sentiment"] = {"label": str(result.label), "compound": result.compound}
    return record


def sort_key(activity: Create) -> datetime:
    """Return the published datetime for sorting (newest first)."""
    return activity["published"]
