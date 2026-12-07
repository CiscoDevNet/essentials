"""Read the access token Graph Explorer sends to Microsoft Graph."""

from __future__ import annotations

import base64
import binascii
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from ess_browser import (
    LOGIN_TIMEOUT_MS,
    NAV_TIMEOUT_MS,
    BrowserSession,
    default_profile_dir,
)
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Page, Request

from .exceptions import GraphExplorerError, SignInRequiredError

GRAPH_EXPLORER_URL = "https://developer.microsoft.com/en-us/graph/graph-explorer"
TOOL_NAME = "ess-microsoft-graph-explorer"

_GRAPH_HOST = "graph.microsoft.com"

# Signed in, Graph Explorer calls /me within seconds of loading to show the
# profile. Past this, assume the session is signed out.
_SIGNED_IN_WAIT_MS = 20_000
_POLL_MS = 250

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GraphExplorerToken:
    """An access token and when it expires."""

    access_token: str = field(repr=False)
    expires_at: datetime


class _BearerCatcher:
    """Request listener that keeps the first bearer token sent to Graph."""

    def __init__(self) -> None:
        self.token: str | None = None

    def __call__(self, request: Request) -> None:
        if self.token is not None or urlparse(request.url).hostname != _GRAPH_HOST:
            return
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            self.token = value.strip()


def token_expiry(token: str) -> datetime:
    """Return a JWT's ``exp`` claim as an aware UTC datetime.

    The signature is not checked: Graph verifies the token, and this only
    reports when it stops working.

    Raises:
        GraphExplorerError: The token is not a JWT with a numeric ``exp``.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return datetime.fromtimestamp(int(claims["exp"]), timezone.utc)
    except (
        IndexError,
        KeyError,
        TypeError,
        ValueError,
        binascii.Error,
        UnicodeDecodeError,
    ) as exc:
        msg = "Graph Explorer sent a token that is not a readable JWT."
        raise GraphExplorerError(msg) from exc


def _wait_for_token(page: Page, catcher: _BearerCatcher, timeout_ms: int) -> bool:
    """Let the page run until a bearer token is seen or *timeout_ms* passes."""
    deadline = time.monotonic() + timeout_ms / 1000
    while catcher.token is None and time.monotonic() < deadline:
        page.wait_for_timeout(_POLL_MS)
    return catcher.token is not None


def _sign_in(page: Page, catcher: _BearerCatcher, timeout_ms: int) -> None:
    """Start Graph Explorer's sign-in and wait for the user to finish it."""
    sign_in = page.get_by_role("button", name="Sign in")
    if sign_in.count():
        sign_in.first.click()
        logger.info("Finish signing in in the browser window")
    else:
        logger.info("Sign in to Graph Explorer in the browser window")
    if not _wait_for_token(page, catcher, timeout_ms):
        msg = f"Sign-in did not finish within {timeout_ms // 1000}s."
        raise GraphExplorerError(msg)


def get_token(
    *,
    headed: bool = False,
    profile_dir: Path | str | None = None,
    login_timeout_ms: int = LOGIN_TIMEOUT_MS,
) -> GraphExplorerToken:
    """Open Graph Explorer and return the token it sends to Microsoft Graph.

    Graph Explorer keeps its sign-in in the browser profile and renews its
    token silently, so after one visible sign-in, headless runs return a
    current token in seconds. The token is read from the ``Authorization``
    header of Graph Explorer's own request to ``graph.microsoft.com``; no
    identity-provider hosts need to be known.

    Args:
        headed: Show the browser window. When the session is signed out,
            click "Sign in" and wait for the user to finish.
        profile_dir: Browser profile directory. Defaults to
            ``~/.ess-microsoft-graph-explorer/browser-profile``.
        login_timeout_ms: How long a visible sign-in may take.

    Raises:
        SignInRequiredError: Headless, and the saved session is signed out.
        GraphExplorerError: Sign-in timed out, the window was closed, or the
            token was unreadable.
    """
    catcher = _BearerCatcher()
    profile = profile_dir or default_profile_dir(TOOL_NAME)
    try:
        with BrowserSession(headed=headed, profile_dir=profile) as session:
            session.context.on("request", catcher)
            page = session.new_page()
            page.goto(GRAPH_EXPLORER_URL, wait_until="load", timeout=NAV_TIMEOUT_MS)
            if not _wait_for_token(page, catcher, _SIGNED_IN_WAIT_MS):
                if not headed:
                    msg = "Graph Explorer is signed out in the saved browser session."
                    raise SignInRequiredError(msg)
                _sign_in(page, catcher, login_timeout_ms)
    except PlaywrightError as exc:
        msg = f"The browser stopped before Graph Explorer sent a token: {exc.message}"
        raise GraphExplorerError(msg) from exc

    if catcher.token is None:
        msg = "Graph Explorer did not send a token."
        raise GraphExplorerError(msg)
    return GraphExplorerToken(catcher.token, token_expiry(catcher.token))
