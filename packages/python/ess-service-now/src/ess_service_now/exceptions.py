"""Domain exceptions for the ess-service-now library."""


class ServiceNowError(Exception):
    """Base exception for all ess-service-now errors."""


class AuthenticationError(ServiceNowError):
    """SSO authentication failed, or the session is expired or unauthorized."""


class RecordNotFoundError(ServiceNowError):
    """The record does not exist, or an ACL hides it from the signed-in user."""


class APIError(ServiceNowError):
    """The ServiceNow Table API returned an error."""

    def __init__(self, status: int, message: str) -> None:
        self.status = status
        super().__init__(f"ServiceNow API error (HTTP {status}): {message}")


class FormError(ServiceNowError):
    """A classic UI form did not load, accept a value, or save."""


class InputParseError(ServiceNowError):
    """The input is not a ServiceNow record URL or sys_id."""
