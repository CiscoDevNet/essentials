"""Authenticated ServiceNow browser session for Table API reads and classic forms."""

import json
import logging
import re
from collections.abc import Sequence
from http import HTTPStatus
from pathlib import Path
from typing import Any, Self
from urllib.parse import quote, urlencode

from ess_browser import (
    LOGIN_TIMEOUT_MS,
    NAV_TIMEOUT_MS,
    BrowserSession,
    default_profile_dir,
)
from playwright.sync_api import Page
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from .exceptions import (
    APIError,
    AuthenticationError,
    RecordNotFoundError,
    ServiceNowError,
)
from .form import FORM_TIMEOUT_MS, ClassicForm
from .links import is_servicenow_host

logger = logging.getLogger(__name__)

TOOL_NAME = "ess-service-now"
DEFAULT_PROFILE_DIR = default_profile_dir(TOOL_NAME)
HEADLESS_LOGIN_TIMEOUT_MS = 30_000

_ERROR_BODY_LIMIT = 500
_UNAUTHORIZED = {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}
_HOSTNAME = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")

# Runs inside the signed-in page: the session cookies plus the g_ck CSRF
# token authorize Table API calls without an OAuth client.
_FETCH_JS = """\
async ([url]) => {
    const resp = await fetch(url, {
        credentials: "include",
        headers: {"Accept": "application/json", "X-UserToken": window.g_ck || ""},
    });
    return {status: resp.status, ok: resp.ok, body: await resp.text()};
}"""


def normalize_instance(instance: str) -> str:
    """Return the bare hostname of a ServiceNow instance.

    Accepts ``example.service-now.com`` or ``https://example.service-now.com/``.

    Raises:
        ServiceNowError: If *instance* has a path, query, port, or credentials,
            or is not ``service-now.com`` or one of its subdomains.
    """
    host = instance.strip().lower().removeprefix("https://").rstrip("/")
    if not _HOSTNAME.match(host) or not is_servicenow_host(host):
        message = f"Not a ServiceNow instance: {instance!r}"
        raise ServiceNowError(message)
    return host


class ServiceNowSession:
    """A signed-in ServiceNow session driven through system Chrome.

    Signs in with SSO on enter (reusing the persistent browser profile), then
    reads records through the Table API from inside the page and opens
    classic forms for edits that the Table API's ACLs do not allow.

    Example:
        >>> with ServiceNowSession("example.service-now.com") as sn:
        ...     app = sn.table_get("cmdb_ci_business_app", sys_id)
        ...     with sn.open_form("cmdb_ci_business_app", sys_id) as form:
        ...         form.display_of("name")

    Args:
        instance: ServiceNow hostname, such as ``example.service-now.com``.
        headed: Show the browser window. Needed when SSO or Duo prompts.
        profile_dir: Persistent Chrome profile; defaults to
            ``~/.ess-service-now/browser-profile``.
        extra_auth_domains: Company IdP hosts that count as SSO redirects.
        login_timeout_ms: How long to wait for SSO when headed.
    """

    def __init__(
        self,
        instance: str,
        *,
        headed: bool = False,
        profile_dir: Path | str | None = None,
        extra_auth_domains: Sequence[str] = (),
        login_timeout_ms: int = LOGIN_TIMEOUT_MS,
    ) -> None:
        host = normalize_instance(instance)
        self.instance = host
        self.base_url = f"https://{host}"
        self._headed = headed
        self._profile_dir = Path(profile_dir) if profile_dir else DEFAULT_PROFILE_DIR
        self._extra_auth_domains = tuple(extra_auth_domains)
        self._login_timeout_ms = login_timeout_ms
        self._browser: BrowserSession | None = None
        self._api_page: Page | None = None

    def __enter__(self) -> Self:
        self._browser = BrowserSession(
            headed=self._headed, profile_dir=self._profile_dir
        )
        self._browser.__enter__()
        try:
            self._api_page = self._browser.new_page()
            self._sign_in(self._api_page)
        except BaseException:
            self._browser.__exit__(None, None, None)
            self._browser = None
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        if self._browser is not None:
            self._browser.__exit__(*exc)
        self._browser = None
        self._api_page = None

    def _sign_in(self, page: Page) -> None:
        target = f"{self.base_url}/"
        page.goto(target, wait_until="load", timeout=NAV_TIMEOUT_MS)
        if BrowserSession.is_auth_redirect(
            page.url, target, extra_auth_domains=self._extra_auth_domains
        ):
            timeout_ms = (
                self._login_timeout_ms if self._headed else HEADLESS_LOGIN_TIMEOUT_MS
            )
            logger.info("SSO redirect detected; waiting for login")
            try:
                BrowserSession.wait_for_login(page, target, timeout_ms=timeout_ms)
            except PlaywrightTimeoutError as exc:
                hint = "" if self._headed else " Re-run with --headed to sign in."
                message = f"ServiceNow SSO sign-in did not complete.{hint}"
                raise AuthenticationError(message) from exc
        try:
            page.wait_for_function("() => !!window.g_ck", timeout=NAV_TIMEOUT_MS)
        except PlaywrightTimeoutError as exc:
            message = f"{self.instance} did not start a session (no g_ck token)."
            raise AuthenticationError(message) from exc
        logger.info("Signed in to %s", self.instance)

    @property
    def page(self) -> Page:
        """The signed-in page used for Table API calls."""
        if self._api_page is None:
            message = "ServiceNowSession is not open; use it as a context manager."
            raise ServiceNowError(message)
        return self._api_page

    def api_get(self, path: str, params: dict[str, str] | None = None) -> Any:
        """GET a ServiceNow REST path and return the JSON ``result``.

        Raises:
            AuthenticationError: On HTTP 401 or 403.
            RecordNotFoundError: On HTTP 404.
            APIError: On any other error status or a non-JSON body.
        """
        url = f"{self.base_url}{path}"
        if params:
            url = f"{url}?{urlencode(params)}"
        response = self.page.evaluate(_FETCH_JS, [url])
        status = int(response["status"])
        body = str(response["body"])
        if status in _UNAUTHORIZED:
            message = f"Not authorized for {path} (HTTP {status})."
            raise AuthenticationError(message)
        if status == HTTPStatus.NOT_FOUND:
            message = f"Not found: {path}"
            raise RecordNotFoundError(message)
        if not response["ok"]:
            raise APIError(status, body[:_ERROR_BODY_LIMIT])
        try:
            return json.loads(body)["result"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            raise APIError(
                status, f"Unexpected response: {body[:_ERROR_BODY_LIMIT]}"
            ) from exc

    def table_get(
        self,
        table: str,
        sys_id: str,
        *,
        fields: Sequence[str] = (),
        display_value: str = "all",
    ) -> dict[str, Any]:
        """Read one record through the Table API.

        Args:
            table: Table name, such as ``cmdb_ci_business_app``.
            sys_id: Record sys_id.
            fields: Fields to return; all readable fields when empty.
            display_value: ``"true"``, ``"false"``, or ``"all"`` (each field
                becomes ``{"value": ..., "display_value": ...}``).
        """
        params = {
            "sysparm_display_value": display_value,
            "sysparm_exclude_reference_link": "true",
        }
        if fields:
            params["sysparm_fields"] = ",".join(fields)
        return self.api_get(f"/api/now/table/{quote(table)}/{quote(sys_id)}", params)

    def table_query(
        self,
        table: str,
        query: str,
        *,
        fields: Sequence[str] = (),
        limit: int = 100,
        display_value: str = "all",
    ) -> list[dict[str, Any]]:
        """Query a table with an encoded query through the Table API."""
        params = {
            "sysparm_query": query,
            "sysparm_limit": str(limit),
            "sysparm_display_value": display_value,
            "sysparm_exclude_reference_link": "true",
        }
        if fields:
            params["sysparm_fields"] = ",".join(fields)
        return self.api_get(f"/api/now/table/{quote(table)}", params)

    def form_url(self, table: str, sys_id: str, *, view: str | None = None) -> str:
        """Return the classic form URL for a record."""
        params = {"sys_id": sys_id}
        if view:
            params["sysparm_view"] = view
        return f"{self.base_url}/{quote(table)}.do?{urlencode(params)}"

    def open_form(
        self,
        table: str,
        sys_id: str,
        *,
        view: str | None = None,
        timeout_ms: int = FORM_TIMEOUT_MS,
    ) -> ClassicForm:
        """Open a record's classic form in a new tab.

        Close it with :meth:`ClassicForm.close` or a ``with`` block.
        """
        if self._browser is None:
            message = "ServiceNowSession is not open; use it as a context manager."
            raise ServiceNowError(message)
        page = self._browser.new_page()
        try:
            return ClassicForm.open(
                page,
                self.form_url(table, sys_id, view=view),
                sys_id=sys_id,
                timeout_ms=timeout_ms,
            )
        except BaseException:
            page.close()
            raise
