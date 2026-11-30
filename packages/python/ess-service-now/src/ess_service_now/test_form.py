"""Tests for ess_service_now.form."""

from typing import Any
from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Error as PlaywrightError

from ess_service_now.exceptions import FormError, RecordNotFoundError
from ess_service_now.form import ClassicForm

_SYS_ID = "0123456789abcdef0123456789abcdef"
_URL = f"https://example.service-now.com/cmdb_ci_business_app.do?sys_id={_SYS_ID}"


class _FakeForm:
    """Answers the JavaScript ClassicForm sends, keyed by a snippet of each script."""

    def __init__(self) -> None:
        self.ready = True
        self.values: dict[str, str] = {"name": "Alpha"}
        self.actions = ["sysverb_update_and_stay", "sysverb_ba_update"]
        self.missing: list[str] = []
        self.errors: list[str] = []
        self.new_record = False
        self.sys_id = _SYS_ID
        self.stale = False

    def _mark_stale(self, _arg: Any) -> None:
        self.stale = True

    def _set_value(self, arg: list[str]) -> None:
        name, value = arg
        self.values[name] = value

    def evaluate(self, script: str, arg: Any = None) -> Any:
        handlers = [
            ("readyState", lambda _: self.ready and not self.stale),
            ("__essServiceNowStale = true", self._mark_stale),
            ("isNewRecord", lambda _: self.new_record),
            ("getUniqueValue", lambda _: self.sys_id),
            ("!!g_form.getControl", lambda name: name in self.values),
            ("g_form.setValue", self._set_value),
            ("g_form.getValue(name)", lambda name: self.values.get(name, "")),
            ('querySelectorAll(\n    "button', lambda _: self.actions),
            ("outputmsg_error", lambda _: self.errors),
            ("getMissingFields", lambda _: self.missing),
            ("getTableName()", lambda _: "cmdb_ci_business_app"),
        ]
        for snippet, handler in handlers:
            if snippet in script:
                return handler(arg)
        message = f"unexpected script: {script[:60]}"
        raise AssertionError(message)


def _page(fake: _FakeForm) -> tuple[MagicMock, MagicMock]:
    frame = MagicMock()
    frame.evaluate.side_effect = fake.evaluate
    page = MagicMock()
    page.frames = [frame]
    page.url = _URL
    return page, frame


def test_open_finds_inner_frame() -> None:
    fake = _FakeForm()
    page, frame = _page(fake)
    shell = MagicMock()
    shell.evaluate.return_value = False
    broken = MagicMock()
    broken.evaluate.side_effect = PlaywrightError("detached")
    page.frames = [shell, broken, frame]

    form = ClassicForm.open(page, _URL, sys_id=_SYS_ID, timeout_ms=1_000)

    page.goto.assert_called_once()
    assert form.get_value("name") == "Alpha"
    assert form.table == "cmdb_ci_business_app"


def test_open_new_record_is_not_found() -> None:
    fake = _FakeForm()
    fake.new_record = True
    page, _ = _page(fake)

    with pytest.raises(RecordNotFoundError, match="new, empty form"):
        ClassicForm.open(page, _URL, timeout_ms=1_000)


def test_open_other_record_is_not_found() -> None:
    fake = _FakeForm()
    fake.sys_id = "f" * 32
    page, _ = _page(fake)

    with pytest.raises(RecordNotFoundError):
        ClassicForm.open(page, _URL, sys_id=_SYS_ID, timeout_ms=1_000)


def test_open_times_out_without_g_form() -> None:
    fake = _FakeForm()
    fake.ready = False
    page, _ = _page(fake)

    with pytest.raises(FormError, match="No classic form"):
        ClassicForm.open(page, _URL, timeout_ms=0)


def test_set_value_verifies_field() -> None:
    fake = _FakeForm()
    page, frame = _page(fake)
    form = ClassicForm(page, frame)

    form.set_value("name", "Beta")

    assert fake.values["name"] == "Beta"
    with pytest.raises(FormError, match="not on the"):
        form.set_value("missing_field", "x")


def test_wait_for_date_polls_until_value_arrives() -> None:
    fake = _FakeForm()
    fake.values["due"] = "2025-09-18"
    page, frame = _page(fake)
    page.wait_for_timeout.side_effect = lambda _ms: fake.values.update(due="2026-11-05")
    form = ClassicForm(page, frame)

    form.wait_for_date("due", "2026-11-05")

    page.wait_for_timeout.assert_called_once()


def test_wait_for_date_times_out() -> None:
    fake = _FakeForm()
    fake.values["due"] = "2025-09-18"
    page, frame = _page(fake)
    form = ClassicForm(page, frame)

    with pytest.raises(FormError, match="2025-09-18"):
        form.wait_for_date("due", "2026-11-05", timeout_ms=0)


def test_click_action_reloads_and_relocates() -> None:
    fake = _FakeForm()
    page, frame = _page(fake)
    form = ClassicForm(page, frame)

    def _reload(**_kwargs: Any) -> None:
        fake.stale = False

    frame.locator.return_value.first.click.side_effect = _reload

    form.click_action("sysverb_ba_update")

    frame.locator.assert_called_once_with('[id="sysverb_ba_update"]')


def test_click_unknown_action_raises() -> None:
    page, frame = _page(_FakeForm())
    form = ClassicForm(page, frame)

    with pytest.raises(FormError, match="not on the"):
        form.click_action("sysverb_delete")


def test_unclickable_action_is_form_error() -> None:
    page, frame = _page(_FakeForm())
    form = ClassicForm(page, frame)
    frame.locator.return_value.first.click.side_effect = PlaywrightError("hidden")

    with pytest.raises(FormError, match="sysverb_ba_update"):
        form.click_action("sysverb_ba_update")


def test_blocked_click_reports_dialogs() -> None:
    fake = _FakeForm()
    page, frame = _page(fake)
    form = ClassicForm(page, frame, timeout_ms=0)

    def _blocked(**_kwargs: Any) -> None:
        dialog = MagicMock()
        dialog.message = "Please fill in Resiliency"
        form._on_dialog(dialog)  # noqa: SLF001
        dialog.dismiss.assert_called_once()

    frame.locator.return_value.first.click.side_effect = _blocked

    with pytest.raises(FormError, match="Please fill in Resiliency"):
        form.click_action("sysverb_update_and_stay")


def test_save_refuses_missing_mandatory_fields() -> None:
    fake = _FakeForm()
    fake.missing = ["u_owner"]
    page, frame = _page(fake)
    form = ClassicForm(page, frame)

    with pytest.raises(FormError, match="u_owner"):
        form.save()

    frame.locator.assert_not_called()


def test_save_reports_errors_after_reload() -> None:
    fake = _FakeForm()
    page, frame = _page(fake)
    form = ClassicForm(page, frame)

    def _reload_with_error(**_kwargs: Any) -> None:
        fake.stale = False
        fake.errors = ["Invalid update"]

    frame.locator.return_value.first.click.side_effect = _reload_with_error

    with pytest.raises(FormError, match="Invalid update"):
        form.save()


def test_close_removes_listener_and_closes_page() -> None:
    page, frame = _page(_FakeForm())

    with ClassicForm(page, frame):
        page.on.assert_called_once()

    page.remove_listener.assert_called_once()
    page.close.assert_called_once()
