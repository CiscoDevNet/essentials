"""Find ServiceNow record links in pasted text, HTML, or email messages."""

import email
import html
import re
from dataclasses import dataclass
from email import policy
from urllib.parse import parse_qs, unquote, urlparse

from .exceptions import InputParseError

_SYS_ID = re.compile(r"^[0-9a-f]{32}$")
_MAX_WRAPPER_DEPTH = 3
_MAX_LABEL_LENGTH = 100
_WRAPPER_PARAMS = ("uri", "url", "target")
_CLASSIC_TARGET_MARKER = "/params/target/"

_HTML_HINT = re.compile(
    r"<(?:a|td|p|div|br|html|body|table|span)\b[^>]*>", re.IGNORECASE
)
_HTML_ANCHOR = re.compile(
    r"<a\b[^>]*?\bhref\s*=\s*([\"'])(?P<url>.*?)\1[^>]*>(?P<label>.*?)</a\s*>",
    re.IGNORECASE | re.DOTALL,
)
_HTML_DROP_BLOCKS = re.compile(
    r"<(head|style|script)\b.*?</\1\s*>", re.IGNORECASE | re.DOTALL
)
_HTML_CELL_END = re.compile(r"</t[dh]\s*>", re.IGNORECASE)
_HTML_LINE_BREAK = re.compile(
    r"<br\s*/?>|</(?:p|div|tr|li|h[1-6]|table)\s*>", re.IGNORECASE
)
_HTML_TAG = re.compile(r"<[^>]+>")
_LINK_START = "\x02"
_LINK_END = "\x03"

_LINK = re.compile(
    r"\[(?P<md_label>[^\]\n]+)\]\((?P<md_url>https?://[^)\s]+)\)"
    r"|<(?P<angle_url>https?://[^>\s]+)>"
    r"|(?P<bare_url>https?://[^\s<>\"'\])]+)"
)
_LABEL_SEPARATOR = re.compile(r"\t| {2,}|\|")


@dataclass(frozen=True)
class RecordLink:
    """A ServiceNow record found in text.

    Attributes:
        sys_id: The record's 32-character sys_id.
        table: Table name from the URL, or ``None`` for a bare sys_id.
        instance: ServiceNow hostname, or ``None`` for a bare sys_id.
        url: The URL as it appeared in the text, or ``""`` for a bare sys_id.
        label: Text the link was attached to, such as the anchor text or
            the words before an Outlook-style ``Label<https://...>`` link.
        trailing_text: Text after the link on the same line, such as the
            next column of an email table.
    """

    sys_id: str
    table: str | None = None
    instance: str | None = None
    url: str = ""
    label: str | None = None
    trailing_text: str = ""


def is_servicenow_host(hostname: str) -> bool:
    """Return True if *hostname* is ``service-now.com`` or one of its subdomains."""
    host = hostname.lower()
    return host == "service-now.com" or host.endswith(".service-now.com")


def _looks_like_message(text: str) -> bool:
    head, separator, _ = text.lstrip().partition("\n\n")
    if not separator:
        return False
    names = {
        line.split(":", 1)[0].strip().lower()
        for line in head.splitlines()
        if ":" in line and not line[:1].isspace()
    }
    return "content-type" in names or "mime-version" in names


def _message_text(raw: str) -> str:
    message = email.message_from_string(raw, policy=policy.default)
    html_parts: list[str] = []
    plain_parts: list[str] = []
    for part in message.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        content_type = part.get_content_type()
        if content_type == "text/html":
            html_parts.append(part.get_content())
        elif content_type == "text/plain":
            plain_parts.append(part.get_content())
    if html_parts:
        return html_to_text("\n".join(html_parts))
    return "\n".join(plain_parts)


def html_to_text(markup: str) -> str:
    """Flatten HTML to text, keeping links as ``Label<https://...>``.

    Table cells become tab-separated and block elements become lines, so a
    row such as ``<td><a href=...>App</a></td><td>2025-01-31</td>`` reads
    ``App<https://...>\\t2025-01-31``.
    """

    def _anchor(match: re.Match[str]) -> str:
        label = _HTML_TAG.sub("", match["label"]).strip()
        return f"{label}{_LINK_START}{html.unescape(match['url'])}{_LINK_END}"

    text = _HTML_DROP_BLOCKS.sub("", markup)
    text = re.sub(r"\s+", " ", text)
    text = _HTML_ANCHOR.sub(_anchor, text)
    text = _HTML_CELL_END.sub("\t", text)
    text = _HTML_LINE_BREAK.sub("\n", text)
    text = _HTML_TAG.sub("", text)
    text = html.unescape(text).replace("\xa0", " ")
    text = text.replace(_LINK_START, "<").replace(_LINK_END, ">")
    lines = (_tidy_line(line) for line in text.splitlines())
    return "\n".join(line for line in lines if line)


def _tidy_line(line: str) -> str:
    """Collapse runs of spaces and trim spaces around tab-separated cells."""
    cells = (
        " ".join(word for word in cell.split(" ") if word) for cell in line.split("\t")
    )
    return "\t".join(cells).strip()


def plain_text(raw: str) -> str:
    """Return *raw* as plain text, decoding an email message or HTML first."""
    text = raw.replace("\r\n", "\n")
    if _looks_like_message(text):
        return _message_text(text)
    if _HTML_HINT.search(text):
        return html_to_text(text)
    return text


def _unwrap(host: str, inner: str, depth: int) -> tuple[str, str, str] | None:
    inner = unquote(inner)
    if "://" not in inner:
        inner = f"https://{host}/{inner.lstrip('/')}"
    parsed = urlparse(inner)
    inner_host = (parsed.hostname or host).lower()
    if not is_servicenow_host(inner_host):
        return None
    return _record_from_parts(inner_host, parsed.path, parsed.query, depth + 1)


def _wrapped_record(
    host: str, path: str, params: dict[str, list[str]], depth: int
) -> tuple[str, str, str] | None:
    targets = [params[key][0] for key in _WRAPPER_PARAMS if params.get(key)]
    if _CLASSIC_TARGET_MARKER in path:
        targets.append(path.split(_CLASSIC_TARGET_MARKER, 1)[1])
    for target in targets:
        found = _unwrap(host, target, depth)
        if found:
            return found
    return None


def _record_from_parts(
    host: str, path: str, query: str, depth: int
) -> tuple[str, str, str] | None:
    params = parse_qs(query)
    if depth < _MAX_WRAPPER_DEPTH:
        found = _wrapped_record(host, path, params, depth)
        if found:
            return found

    segments = [segment for segment in path.split("/") if segment]
    sys_ids = params.get("sys_id", [])
    if segments and segments[-1].endswith(".do") and sys_ids:
        sys_id = sys_ids[0].lower()
        if _SYS_ID.match(sys_id):
            return host, segments[-1].removesuffix(".do"), sys_id

    if "record" in segments:
        index = segments.index("record")
        if len(segments) > index + 2 and _SYS_ID.match(segments[index + 2].lower()):
            return host, segments[index + 1], segments[index + 2].lower()
    return None


def parse_record_url(url: str) -> tuple[str, str, str] | None:
    """Return ``(instance, table, sys_id)`` for a ServiceNow record URL.

    Understands classic links (``table.do?sys_id=...``), ``nav_to.do?uri=``
    wrappers, Next Experience ``/now/nav/ui/classic/params/target/...``
    links, and workspace ``.../record/<table>/<sys_id>`` links. Returns
    ``None`` for any other URL, including non-ServiceNow hosts.
    """
    parsed = urlparse(html.unescape(url.strip()))
    host = (parsed.hostname or "").lower()
    if not is_servicenow_host(host):
        return None
    return _record_from_parts(host, parsed.path, parsed.query, 0)


def _label_from(prefix: str) -> str | None:
    label = _LABEL_SEPARATOR.split(prefix)[-1].strip(" :-\u2013\u2014")
    if not label or len(label) > _MAX_LABEL_LENGTH:
        return None
    return label


def _links_in_line(line: str) -> list[RecordLink]:
    matches = list(_LINK.finditer(line))
    links: list[RecordLink] = []
    position = 0
    for index, match in enumerate(matches):
        url = match["md_url"] or match["angle_url"] or match["bare_url"]
        label = match["md_label"] or _label_from(line[position : match.start()])
        next_start = matches[index + 1].start() if index + 1 < len(matches) else None
        trailing = line[match.end() : next_start].strip()
        position = match.end()
        record = parse_record_url(url)
        if record is None:
            continue
        instance, table, sys_id = record
        links.append(
            RecordLink(
                sys_id=sys_id,
                table=table,
                instance=instance,
                url=html.unescape(url),
                label=label.strip() if label else None,
                trailing_text=trailing,
            )
        )
    return links


def extract_record_links(text: str, *, table: str | None = None) -> list[RecordLink]:
    """Find every ServiceNow record link in *text*.

    *text* may be plain text, Markdown, HTML, or a whole email message
    (``.eml`` source). Links are deduplicated by instance, table, and sys_id,
    keeping the first occurrence and the first non-empty label.

    Args:
        text: The text to scan.
        table: Keep only links to this table (for example
            ``cmdb_ci_business_app``).

    Returns:
        The links in the order they first appear.
    """
    found: dict[tuple[str | None, str | None, str], RecordLink] = {}
    for line in plain_text(text).splitlines():
        for link in _links_in_line(line):
            if table and link.table != table:
                continue
            key = (link.instance, link.table, link.sys_id)
            existing = found.get(key)
            if existing is None:
                found[key] = link
            elif existing.label is None and link.label:
                found[key] = RecordLink(
                    sys_id=existing.sys_id,
                    table=existing.table,
                    instance=existing.instance,
                    url=existing.url,
                    label=link.label,
                    trailing_text=existing.trailing_text or link.trailing_text,
                )
    return list(found.values())


def parse_record_ref(raw: str, *, table: str | None = None) -> RecordLink:
    """Parse one ServiceNow record URL or bare sys_id.

    Args:
        raw: A record URL (with or without ``https://``) or a 32-character sys_id.
        table: When given, a URL must point at this table, and a bare
            sys_id is assumed to belong to it.

    Raises:
        InputParseError: If *raw* is neither, or points at another table.
    """
    stripped = raw.strip()
    if _SYS_ID.match(stripped.lower()):
        return RecordLink(sys_id=stripped.lower(), table=table)

    url = stripped if "://" in stripped else f"https://{stripped.lstrip('/')}"
    record = parse_record_url(url)
    if record is None:
        message = f"Not a ServiceNow record URL or sys_id: {stripped!r}"
        raise InputParseError(message)
    instance, record_table, sys_id = record
    if table and record_table != table:
        message = (
            f"Expected a {table} record but {stripped!r} is a {record_table} record."
        )
        raise InputParseError(message)
    return RecordLink(sys_id=sys_id, table=record_table, instance=instance, url=url)
