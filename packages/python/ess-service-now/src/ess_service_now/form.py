"""Drive a ServiceNow classic UI form (``g_form``) in an authenticated page."""

import logging
import time
from typing import Any, Self

from playwright.sync_api import Dialog, Frame, Page
from playwright.sync_api import Error as PlaywrightError

from .exceptions import FormError, RecordNotFoundError

logger = logging.getLogger(__name__)

FORM_TIMEOUT_MS = 60_000
_POLL_MS = 500
_STALE_MARKER = "__essServiceNowStale"

_READY_JS = f"""\
() => {{
  try {{
    return document.readyState === "complete"
      && !window.{_STALE_MARKER}
      && !!(window.g_form && g_form.getTableName && g_form.getTableName());
  }} catch (e) {{
    return false;
  }}
}}"""

_DISPLAY_JS = """\
(name) => {
  const id = g_form.getTableName() + "." + name;
  const control = document.getElementById(id);
  if (control && control.tagName === "SELECT") {
    const option = control.options[control.selectedIndex];
    return option ? option.text.trim() : "";
  }
  const display = document.getElementById("sys_display." + id);
  if (display) return display.value.trim();
  const readOnly = document.getElementById(id + "_nonedit")
    || document.getElementById("sys_readonly." + id);
  if (readOnly) return (readOnly.value ?? readOnly.textContent ?? "").trim();
  return (g_form.getDisplayValue ? g_form.getDisplayValue(name) : "")
    || g_form.getValue(name);
}"""

_DISPLAY_LIST_JS = """\
(name) => {
  const id = g_form.getTableName() + "." + name;
  const select = document.getElementById("select_0" + id);
  if (select) {
    return Array.from(select.options).map((o) => o.text.trim()).filter(Boolean);
  }
  const readOnly = document.getElementById(id + "_nonedit");
  if (readOnly) {
    return readOnly.textContent.split(",").map((s) => s.trim()).filter(Boolean);
  }
  const value = g_form.getValue(name);
  return value ? value.split(",") : [];
}"""

_ISO_DATE_JS = """\
(name) => {
  const value = g_form.getValue(name);
  if (!value || typeof getDateFromFormat !== "function") return value;
  const ms = getDateFromFormat(value, window.g_user_date_format || "yyyy-MM-dd");
  if (!ms) return value;
  const d = new Date(ms);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}"""

_READ_ONLY_JS = """\
(name) => {
  const control = g_form.getControl(name);
  if (!control) return true;
  // isReadOnly takes (GlideUIElement, control); given a field name it always says true.
  if (typeof g_form.getGlideUIElement === "function") {
    return !!g_form.isReadOnly(g_form.getGlideUIElement(name), control);
  }
  return control.disabled || control.readOnly
    || control.classList.contains("readonly")
    || control.getAttribute("writeaccess") === "false";
}"""

_ACTION_IDS_JS = """\
() => Array.from(document.querySelectorAll(
    "button[id][gsft_id], button[id][onclick], button[id].form_action_button"))
  .map((b) => b.id)
  .filter((id, i, all) => all.indexOf(id) === i)"""

_ERROR_MESSAGES_JS = """\
() => Array.from(document.querySelectorAll(
    ".outputmsg_error, .notification-error, .fieldmsg.notification-error"))
  .map((e) => e.textContent.trim())
  .filter(Boolean)"""


class ClassicForm:
    """A record open in the ServiceNow classic form UI.

    ServiceNow's Next Experience shell wraps classic forms in an iframe; this
    class finds whichever frame holds ``g_form`` and re-finds it after any
    action reloads the form. Browser dialogs (``alert``/``confirm``) raised by
    client scripts are dismissed and kept in :attr:`dialog_messages`.

    Use :meth:`ess_service_now.ServiceNowSession.open_form` to create one.
    """

    def __init__(
        self, page: Page, frame: Frame, *, timeout_ms: int = FORM_TIMEOUT_MS
    ) -> None:
        self._page = page
        self._frame = frame
        self._timeout_ms = timeout_ms
        self.dialog_messages: list[str] = []
        page.on("dialog", self._on_dialog)

    @classmethod
    def open(
        cls,
        page: Page,
        url: str,
        *,
        sys_id: str | None = None,
        timeout_ms: int = FORM_TIMEOUT_MS,
    ) -> Self:
        """Navigate *page* to a classic form URL and wait for ``g_form``.

        Raises:
            RecordNotFoundError: If the form opens as a new record, or shows
                a different record than *sys_id*.
            FormError: If no classic form loads within *timeout_ms*.
        """
        logger.info("Opening classic form %s", url)
        page.goto(url, wait_until="load", timeout=timeout_ms)
        form = cls(page, _locate_form_frame(page, timeout_ms), timeout_ms=timeout_ms)
        if form.evaluate("() => g_form.isNewRecord()"):
            message = f"No record at {url}; ServiceNow opened a new, empty form."
            raise RecordNotFoundError(message)
        if sys_id and form.sys_id != sys_id:
            message = f"{url} opened record {form.sys_id}, not {sys_id}."
            raise RecordNotFoundError(message)
        return form

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the page that holds the form."""
        self._page.remove_listener("dialog", self._on_dialog)
        self._page.close()

    def _on_dialog(self, dialog: Dialog) -> None:
        logger.info("Dismissing %s dialog: %s", dialog.type, dialog.message)
        self.dialog_messages.append(dialog.message)
        dialog.dismiss()

    def evaluate(self, script: str, arg: Any = None) -> Any:
        """Run JavaScript in the form's frame and return the result."""
        return self._frame.evaluate(script, arg)

    @property
    def table(self) -> str:
        """Table of the record on the form."""
        return self.evaluate("() => g_form.getTableName()")

    @property
    def sys_id(self) -> str:
        """sys_id of the record on the form."""
        return self.evaluate("() => g_form.getUniqueValue()")

    def current_user(self) -> dict[str, str]:
        """Return the signed-in user's ``sys_id``, ``user_name``, and ``name``."""
        return self.evaluate(
            "() => ({sys_id: g_user.userID, user_name: g_user.userName,"
            " name: g_user.getFullName ? g_user.getFullName() : ''})"
        )

    def has_field(self, name: str) -> bool:
        """Return True if field *name* is on the form."""
        return bool(self.evaluate("(name) => !!g_form.getControl(name)", name))

    def get_value(self, name: str) -> str:
        """Return the stored value of field *name*."""
        return self.evaluate("(name) => g_form.getValue(name)", name)

    def display_of(self, name: str) -> str:
        """Return the value of field *name* as the form displays it."""
        return self.evaluate(_DISPLAY_JS, name)

    def display_list_of(self, name: str) -> list[str]:
        """Return the displayed entries of a list (glide_list) field."""
        return self.evaluate(_DISPLAY_LIST_JS, name)

    def date_of(self, name: str) -> str:
        """Return a date field as ``YYYY-MM-DD``, whatever the user's date format.

        Returns the raw value if it cannot be parsed, and ``""`` if empty.
        """
        return self.evaluate(_ISO_DATE_JS, name)

    def wait_for_date(
        self, name: str, expected: str, *, timeout_ms: int | None = None
    ) -> None:
        """Wait until date field *name* reads *expected* (``YYYY-MM-DD``).

        Client scripts often fill a date through an asynchronous GlideAjax
        call after another field changes; saving before the call returns
        submits the old date.

        Raises:
            FormError: If the field does not read *expected* in time.
        """
        timeout = self._timeout_ms if timeout_ms is None else timeout_ms
        deadline = time.monotonic() + timeout / 1000
        actual = self.date_of(name)
        while actual != expected:
            if time.monotonic() >= deadline:
                message = (
                    f"Field {name!r} reads {actual or 'nothing'!r}, not"
                    f" {expected!r}, after {timeout // 1000}s."
                )
                raise FormError(message)
            self._page.wait_for_timeout(_POLL_MS)
            actual = self.date_of(name)

    def is_read_only(self, name: str) -> bool:
        """Return True if field *name* cannot be edited on the current form."""
        return bool(self.evaluate(_READ_ONLY_JS, name))

    def action_ids(self) -> list[str]:
        """Return the element ids of the form's UI action buttons."""
        return self.evaluate(_ACTION_IDS_JS)

    def error_messages(self) -> list[str]:
        """Return the error messages the form currently shows."""
        return self.evaluate(_ERROR_MESSAGES_JS)

    def missing_fields(self) -> list[str]:
        """Return mandatory fields that are still empty."""
        return list(self.evaluate("() => g_form.getMissingFields() || []"))

    def set_value(self, name: str, value: str) -> None:
        """Set field *name* on the form (not saved until :meth:`save`).

        Raises:
            FormError: If the field is missing or does not take the value.
        """
        if not self.has_field(name):
            message = f"Field {name!r} is not on the {self.table} form."
            raise FormError(message)
        self.evaluate("([name, value]) => g_form.setValue(name, value)", [name, value])
        actual = self.get_value(name)
        if actual != value:
            message = f"Field {name!r} did not take value {value!r} (now {actual!r})."
            raise FormError(message)

    def click_action(self, action_id: str) -> None:
        """Click a UI action button and wait for the form to reload.

        Raises:
            FormError: If the button is missing or cannot be clicked, or the
                form does not reload (for example because a client script
                blocked the submit).
        """
        if action_id not in self.action_ids():
            message = f"UI action {action_id!r} is not on the {self.table} form."
            raise FormError(message)
        dialogs_before = len(self.dialog_messages)
        self.evaluate(f"() => {{ window.{_STALE_MARKER} = true; }}")
        logger.info("Clicking UI action %s", action_id)
        try:
            self._frame.locator(f'[id="{action_id}"]').first.click(
                timeout=self._timeout_ms
            )
            self._frame = _locate_form_frame(self._page, self._timeout_ms)
        except (FormError, PlaywrightError) as exc:
            details = self._blocked_details(dialogs_before)
            message = (
                f"Clicking {action_id!r} did not reload the form; the page is now"
                f" {self._page.url}.{details}"
            )
            raise FormError(message) from exc

    def _blocked_details(self, dialogs_before: int) -> str:
        notes = self.dialog_messages[dialogs_before:]
        try:
            notes += self.error_messages()
        except PlaywrightError:
            pass
        return f" ServiceNow said: {' | '.join(notes)}" if notes else ""

    def save(self, action_id: str = "sysverb_update_and_stay") -> None:
        """Save the form with a UI action, staying on the record by default.

        Raises:
            FormError: If mandatory fields are empty, the save is blocked,
                or the reloaded form shows an error.
        """
        missing = self.missing_fields()
        if missing:
            message = f"Cannot save; mandatory fields are empty: {', '.join(missing)}"
            raise FormError(message)
        self.click_action(action_id)
        errors = self.error_messages()
        if errors:
            message = f"ServiceNow rejected the save: {' | '.join(errors)}"
            raise FormError(message)


def _locate_form_frame(page: Page, timeout_ms: int) -> Frame:
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for frame in page.frames:
            try:
                if frame.evaluate(_READY_JS):
                    return frame
            except PlaywrightError:
                continue
        if time.monotonic() >= deadline:
            message = (
                f"No classic form loaded on {page.url} within {timeout_ms // 1000}s."
            )
            raise FormError(message)
        page.wait_for_timeout(_POLL_MS)
