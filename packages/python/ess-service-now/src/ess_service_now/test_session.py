"""Tests for ess_service_now.session."""

import json
from collections.abc import Iterator
from http import HTTPStatus
from unittest.mock import MagicMock, patch

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from ess_service_now.exceptions import (
    APIError,
    AuthenticationError,
    RecordNotFoundError,
    ServiceNowError,
)
from ess_service_now.session import ServiceNowSession

_HOST = "example.service-now.com"
_SYS_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def browser_cls() -> Iterator[MagicMock]:
    with patch("ess_service_now.session.BrowserSession") as cls:
        cls.is_auth_redirect.return_value = False
        yield cls


def _api_page(browser_cls: MagicMock) -> MagicMock:
    return browser_cls.return_value.new_page.return_value


def _respond(page: MagicMock, status: int, body: object) -> None:
    text = body if isinstance(body, str) else json.dumps(body)
    page.evaluate.return_value = {
        "status": status,
        "ok": HTTPStatus(status).is_success,
        "body": text,
    }


@pytest.mark.parametrize(
    "instance",
    [
        "example.com",
        "https://attacker.example/#.service-now.com",
        "attacker.example/.service-now.com",
        "attacker.example?.service-now.com",
        f"user@{_HOST}",
        f"{_HOST}:8443",
        f"https://{_HOST}/path",
    ],
)
def test_rejects_non_servicenow_instance(instance: str) -> None:
    with pytest.raises(ServiceNowError):
        ServiceNowSession(instance)


def test_normalizes_instance() -> None:
    session = ServiceNowSession(f"https://{_HOST.upper()}/")

    assert session.instance == _HOST
    assert session.base_url == f"https://{_HOST}"


def test_enter_signs_in_and_waits_for_token(browser_cls: MagicMock) -> None:
    with ServiceNowSession(_HOST) as session:
        page = session.page

    page.goto.assert_called_once()
    assert page.goto.call_args.args[0] == f"https://{_HOST}/"
    page.wait_for_function.assert_called_once()
    browser_cls.return_value.__exit__.assert_called_once()


def test_headless_sso_timeout_suggests_headed(browser_cls: MagicMock) -> None:
    browser_cls.is_auth_redirect.return_value = True
    browser_cls.wait_for_login.side_effect = PlaywrightTimeoutError("timeout")

    with pytest.raises(AuthenticationError, match="--headed"), ServiceNowSession(_HOST):
        pass

    browser_cls.return_value.__exit__.assert_called_once()


def test_missing_g_ck_is_authentication_error(browser_cls: MagicMock) -> None:
    _api_page(browser_cls).wait_for_function.side_effect = PlaywrightTimeoutError(
        "timeout"
    )

    with pytest.raises(AuthenticationError, match="g_ck"), ServiceNowSession(_HOST):
        pass


def test_table_get_builds_url_and_returns_result(browser_cls: MagicMock) -> None:
    page = _api_page(browser_cls)

    with ServiceNowSession(_HOST) as session:
        _respond(page, 200, {"result": {"name": "Alpha"}})
        record = session.table_get(
            "cmdb_ci_business_app", _SYS_ID, fields=["name", "number"]
        )

    assert record == {"name": "Alpha"}
    url = page.evaluate.call_args.args[1][0]
    assert url.startswith(
        f"https://{_HOST}/api/now/table/cmdb_ci_business_app/{_SYS_ID}?"
    )
    assert "sysparm_fields=name%2Cnumber" in url
    assert "sysparm_display_value=all" in url


def test_table_query_passes_query_and_limit(browser_cls: MagicMock) -> None:
    page = _api_page(browser_cls)

    with ServiceNowSession(_HOST) as session:
        _respond(page, 200, {"result": [{"name": "Alpha"}]})
        rows = session.table_query("cmdb_ci_business_app", "nameINAlpha,Beta", limit=5)

    assert rows == [{"name": "Alpha"}]
    url = page.evaluate.call_args.args[1][0]
    assert "sysparm_query=nameINAlpha%2CBeta" in url
    assert "sysparm_limit=5" in url


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (401, "", AuthenticationError),
        (403, "", AuthenticationError),
        (404, "", RecordNotFoundError),
        (500, "boom", APIError),
        (200, "<html>login</html>", APIError),
    ],
)
def test_api_errors(
    browser_cls: MagicMock, status: int, body: str, error: type
) -> None:
    page = _api_page(browser_cls)

    with ServiceNowSession(_HOST) as session:
        _respond(page, status, body)
        with pytest.raises(error):
            session.table_get("cmdb_ci_business_app", _SYS_ID)


def test_form_url() -> None:
    session = ServiceNowSession(_HOST)

    url = session.form_url("cmdb_ci_business_app", _SYS_ID, view="Business_Application")

    assert url == (
        f"https://{_HOST}/cmdb_ci_business_app.do"
        f"?sys_id={_SYS_ID}&sysparm_view=Business_Application"
    )


def test_open_form_closes_page_on_failure(browser_cls: MagicMock) -> None:
    form_page = MagicMock()
    browser_cls.return_value.new_page.side_effect = [MagicMock(), form_page]

    with (
        patch(
            "ess_service_now.session.ClassicForm.open",
            side_effect=RecordNotFoundError("x"),
        ),
        ServiceNowSession(_HOST) as session,
        pytest.raises(RecordNotFoundError),
    ):
        session.open_form("cmdb_ci_business_app", _SYS_ID)

    form_page.close.assert_called_once()


def test_page_requires_open_session() -> None:
    with pytest.raises(ServiceNowError, match="context manager"):
        _ = ServiceNowSession(_HOST).page
