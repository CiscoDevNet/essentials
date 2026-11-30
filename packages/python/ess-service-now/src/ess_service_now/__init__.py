"""Read and update ServiceNow records through an authenticated browser session."""

from .exceptions import (
    APIError,
    AuthenticationError,
    FormError,
    InputParseError,
    RecordNotFoundError,
    ServiceNowError,
)
from .form import ClassicForm
from .links import (
    RecordLink,
    extract_record_links,
    html_to_text,
    is_servicenow_host,
    parse_record_ref,
    parse_record_url,
    plain_text,
)
from .session import (
    DEFAULT_PROFILE_DIR,
    TOOL_NAME,
    ServiceNowSession,
    normalize_instance,
)

__all__ = [
    "DEFAULT_PROFILE_DIR",
    "TOOL_NAME",
    "APIError",
    "AuthenticationError",
    "ClassicForm",
    "FormError",
    "InputParseError",
    "RecordLink",
    "RecordNotFoundError",
    "ServiceNowError",
    "ServiceNowSession",
    "extract_record_links",
    "html_to_text",
    "is_servicenow_host",
    "normalize_instance",
    "parse_record_ref",
    "parse_record_url",
    "plain_text",
]
