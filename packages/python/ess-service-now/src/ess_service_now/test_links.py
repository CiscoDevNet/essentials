"""Tests for ess_service_now.links."""

import pytest

from ess_service_now.exceptions import InputParseError
from ess_service_now.links import (
    extract_record_links,
    html_to_text,
    is_servicenow_host,
    parse_record_ref,
    parse_record_url,
    plain_text,
)

_HOST = "example.service-now.com"
_ID_A = "0123456789abcdef0123456789abcdef"
_ID_B = "fedcba9876543210fedcba9876543210"
_TABLE = "cmdb_ci_business_app"
_URL_A = f"https://{_HOST}/{_TABLE}.do?sys_id={_ID_A}"
_URL_B = f"https://{_HOST}/{_TABLE}.do?sys_id={_ID_B}"

_PLAIN = f"""\
Read the program page<https://example.com/program> first.

Business Application    Last Attested Date
Alpha App<{_URL_A}>     2025-05-19
Beta<{_URL_B}>   2025-09-18

See the KB Article<https://{_HOST}/helpzone?id=kb_article&sysparm_article=KB0000001>.
Notification Preferences<https://{_HOST}/nav_to.do?uri=notification_preferences.do%3Fsysparm_notification={_ID_A}>
"""

_HTML = f"""\
<html><head><style>td {{ color: red; }}</style></head><body>
<table><tbody>
<tr><th>Business Application</th><th>Last Attested Date</th></tr>
<tr>
<td style="padding: 3px;"><a href="{_URL_A}">Alpha&nbsp;App</a></td>
<td style="white-space:pre">
2025-05-19</td>
</tr>
<tr>
<td><a href="{_URL_B}">Beta</a></td>
<td>2025-09-18</td>
</tr>
</tbody></table>
<p>Visit <a href="https://example.com/program">the program</a>.</p>
</body></html>
"""


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("service-now.com", True),
        ("example.service-now.com", True),
        ("EXAMPLE.Service-Now.com", True),
        ("service-now.com.example.net", False),
        ("evilservice-now.com", False),
    ],
)
def test_is_servicenow_host(host: str, expected: bool) -> None:
    assert is_servicenow_host(host) is expected


@pytest.mark.parametrize(
    "url",
    [
        _URL_A,
        f"https://{_HOST}/nav_to.do?uri={_TABLE}.do%3Fsys_id%3D{_ID_A}",
        f"https://{_HOST}/now/nav/ui/classic/params/target/{_TABLE}.do%3Fsys_id%3D{_ID_A}",
        f"https://{_HOST}/now/cmdb/record/{_TABLE}/{_ID_A}",
        f"https://{_HOST}/{_TABLE}.do?sys_id={_ID_A.upper()}&sysparm_view=Default",
    ],
)
def test_parse_record_url_forms(url: str) -> None:
    assert parse_record_url(url) == (_HOST, _TABLE, _ID_A)


@pytest.mark.parametrize(
    "url",
    [
        f"https://example.com/{_TABLE}.do?sys_id={_ID_A}",
        f"https://{_HOST}/helpzone?id=kb_article&sysparm_article=KB0000001",
        f"https://{_HOST}/{_TABLE}.do?sys_id=-1",
        f"https://{_HOST}/nav_to.do?uri=https://example.com/{_TABLE}.do%3Fsys_id%3D{_ID_A}",
    ],
)
def test_parse_record_url_rejects(url: str) -> None:
    assert parse_record_url(url) is None


def test_extract_plain_text_outlook_links() -> None:
    links = extract_record_links(_PLAIN)

    assert [(link.sys_id, link.label, link.trailing_text) for link in links] == [
        (_ID_A, "Alpha App", "2025-05-19"),
        (_ID_B, "Beta", "2025-09-18"),
    ]
    assert links[0].instance == _HOST
    assert links[0].table == _TABLE
    assert links[0].url == _URL_A


def test_extract_html_matches_plain_text() -> None:
    plain = [
        (lk.sys_id, lk.label, lk.trailing_text) for lk in extract_record_links(_PLAIN)
    ]
    rich = [
        (lk.sys_id, lk.label, lk.trailing_text) for lk in extract_record_links(_HTML)
    ]

    assert rich == plain


def test_extract_markdown_and_bare_links() -> None:
    text = f"- [Alpha App]({_URL_A}) due soon\n- {_URL_B}\n"

    links = extract_record_links(text)

    assert [(link.sys_id, link.label, link.trailing_text) for link in links] == [
        (_ID_A, "Alpha App", "due soon"),
        (_ID_B, None, ""),
    ]


def test_extract_filters_by_table_and_dedupes() -> None:
    other = f"https://{_HOST}/incident.do?sys_id={_ID_B}"
    text = f"{_URL_A}\nAlpha App<{_URL_A}>\nIncident<{other}>\n"

    links = extract_record_links(text, table=_TABLE)

    assert len(links) == 1
    assert links[0].sys_id == _ID_A
    assert links[0].label == "Alpha App"


def test_extract_keeps_same_sys_id_on_other_instances() -> None:
    other = _URL_A.replace(_HOST, "other.service-now.com")

    links = extract_record_links(f"{_URL_A}\n{other}\n{_URL_A}\n")

    assert [link.instance for link in links] == [_HOST, "other.service-now.com"]


def test_extract_from_email_message_prefers_html() -> None:
    message = (
        "MIME-Version: 1.0\n"
        "Subject: Attestation\n"
        'Content-Type: multipart/alternative; boundary="b"\n'
        "\n"
        "--b\n"
        'Content-Type: text/plain; charset="utf-8"\n'
        "\n"
        f"Alpha App<{_URL_A}>     2025-05-19\n"
        "--b\n"
        'Content-Type: text/html; charset="utf-8"\n'
        "\n"
        f"{_HTML}\n"
        "--b--\n"
    )

    links = extract_record_links(message)

    assert [link.sys_id for link in links] == [_ID_A, _ID_B]
    assert links[0].label == "Alpha App"


def test_html_to_text_keeps_links_and_cells() -> None:
    text = html_to_text(_HTML)

    assert f"Alpha App<{_URL_A}>\t2025-05-19" in text
    assert "color: red" not in text


def test_html_to_text_trims_spaces_around_cells() -> None:
    text = html_to_text("<tr><td>  Alpha   App  </td><td>  2025-05-19 </td></tr>")

    assert text == "Alpha App\t2025-05-19"


def test_plain_text_passes_plain_input_through() -> None:
    assert plain_text("just words\r\nmore") == "just words\nmore"


def test_parse_record_ref_sys_id() -> None:
    link = parse_record_ref(f"  {_ID_A.upper()} ", table=_TABLE)

    assert link.sys_id == _ID_A
    assert link.table == _TABLE
    assert link.instance is None


def test_parse_record_ref_url_without_scheme() -> None:
    link = parse_record_ref(f"{_HOST}/{_TABLE}.do?sys_id={_ID_A}")

    assert (link.instance, link.table, link.sys_id) == (_HOST, _TABLE, _ID_A)


def test_parse_record_ref_rejects_other_table() -> None:
    with pytest.raises(InputParseError, match="incident"):
        parse_record_ref(f"https://{_HOST}/incident.do?sys_id={_ID_A}", table=_TABLE)


def test_parse_record_ref_rejects_garbage() -> None:
    with pytest.raises(InputParseError):
        parse_record_ref("not a record")
