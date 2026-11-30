"""Fetch incident data from a ServiceNow instance via a browser session."""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ess_browser import default_profile_dir
from ess_service_now import (
    RecordNotFoundError,
    ServiceNowSession,
    is_servicenow_host,
    parse_record_url,
)

from .exceptions import IncidentNotFoundError, InputParseError

logger = logging.getLogger(__name__)

TOOL_NAME = "ess-service-now-incident"
DEFAULT_PROFILE_DIR = default_profile_dir(TOOL_NAME)

_TABLE = "incident"
_FIELDS = ("description", "short_description", "number", "sys_id")
_SYS_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_INC_PATTERN = re.compile(r"^INC\d+$", re.IGNORECASE)


@dataclass(frozen=True)
class IncidentQuery:
    """Parsed incident identifier."""

    query_type: str  # "number" or "sys_id"
    value: str
    instance: str | None = None


def _normalize_url(raw: str) -> str:
    """Prepend ``https://`` if *raw* looks like a schemeless URL."""
    if raw.startswith(("http://", "https://")):
        return raw
    if raw.startswith("//"):
        return f"https:{raw}"
    dot = raw.find(".")
    slash = raw.find("/")
    if dot != -1 and (slash == -1 or dot < slash):
        return f"https://{raw}"
    return raw


def _sys_id_in_path(path: str) -> str | None:
    for segment in reversed(path.strip("/").split("/")):
        if _SYS_ID_PATTERN.match(segment):
            return segment
    return None


def parse_incident_input(raw: str) -> IncidentQuery:
    """Parse a raw incident identifier into a structured query.

    Args:
        raw: An incident number (``INC0000001``) or a ServiceNow URL.

    Returns:
        An ``IncidentQuery`` describing how to look up the incident.

    Raises:
        InputParseError: If *raw* is neither a recognisable URL nor an
            incident number.
    """
    stripped = raw.strip()

    normalized = _normalize_url(stripped)
    parsed = urlparse(normalized)
    hostname = (parsed.hostname or "").lower()

    if parsed.scheme in ("http", "https") and hostname:
        if not is_servicenow_host(hostname):
            message = (
                f"URL hostname {hostname!r} is not a ServiceNow instance. "
                "Expected service-now.com or a *.service-now.com domain."
            )
            raise InputParseError(message)

        record = parse_record_url(normalized)
        if record:
            return IncidentQuery("sys_id", record[2], hostname)
        sys_id = _sys_id_in_path(parsed.path)
        if sys_id:
            return IncidentQuery("sys_id", sys_id, hostname)

        message = f"Could not extract a sys_id from URL: {stripped}"
        raise InputParseError(message)

    if _INC_PATTERN.match(stripped):
        return IncidentQuery("number", stripped.upper())

    message = (
        f"Unrecognised input: {stripped!r}. "
        "Provide an incident number (INC...) or a ServiceNow URL."
    )
    raise InputParseError(message)


def _resolve_instance(query: IncidentQuery, override: str | None) -> str:
    """Pick the effective ServiceNow instance and validate the hostname."""
    effective = query.instance or override
    if not effective:
        message = (
            "No ServiceNow instance specified. Pass a full ServiceNow URL "
            "as the identifier, or supply instance=<hostname>."
        )
        raise InputParseError(message)
    if not is_servicenow_host(effective):
        message = (
            f"Instance {effective!r} is not a ServiceNow domain. "
            "Expected service-now.com or a *.service-now.com domain."
        )
        raise InputParseError(message)
    return effective


def _read_incident(session: ServiceNowSession, query: IncidentQuery) -> dict[str, Any]:
    not_found = f"No incident found for {query.value}"
    if query.query_type == "sys_id":
        try:
            return session.table_get(
                _TABLE, query.value, fields=_FIELDS, display_value="false"
            )
        except RecordNotFoundError as exc:
            raise IncidentNotFoundError(not_found) from exc

    records = session.table_query(
        _TABLE,
        f"number={query.value}",
        fields=_FIELDS,
        limit=1,
        display_value="false",
    )
    if not records:
        raise IncidentNotFoundError(not_found)
    return records[0]


def get_incident(
    raw_input: str,
    *,
    instance: str | None = None,
    headed: bool = False,
    profile_dir: Path | str | None = None,
    extra_auth_domains: Sequence[str] = (),
) -> dict[str, Any]:
    """Fetch an incident record from a ServiceNow instance.

    The instance hostname is resolved in this order:
    1. The host embedded in *raw_input* if it is a URL.
    2. The *instance* keyword argument.

    Args:
        raw_input: An incident number (``INC0000001``) or a ServiceNow URL.
        instance: ServiceNow instance hostname. Required when *raw_input*
            is a bare incident number.
        headed: Show the browser window for first-time SSO login.
        profile_dir: Browser profile directory for session persistence.
            Defaults to ``DEFAULT_PROFILE_DIR`` when omitted.
        extra_auth_domains: IdP host patterns to recognize as an SSO
            redirect in addition to ``ess_browser.AUTH_DOMAINS``. Name
            your organization's own login hosts here.

    Returns:
        A dict with keys ``number``, ``sys_id``, ``short_description``,
        and ``description``.

    Raises:
        InputParseError: If *raw_input* cannot be parsed or no instance
            can be resolved.
        AuthenticationError: If SSO authentication fails or the session
            is not authorized.
        IncidentNotFoundError: If the incident does not exist.
        APIError: If the Table API returns an error status or non-JSON body.
    """
    query = parse_incident_input(raw_input)
    effective_instance = _resolve_instance(query, instance)

    logger.info("Fetching incident %s from %s", query.value, effective_instance)
    with ServiceNowSession(
        effective_instance,
        headed=headed,
        profile_dir=profile_dir or DEFAULT_PROFILE_DIR,
        extra_auth_domains=extra_auth_domains,
    ) as session:
        return _read_incident(session, query)
