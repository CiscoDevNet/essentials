"""Domain exceptions for the ess-service-now-incident library.

Sign-in and Table API errors come from the shared ``ess-service-now``
session, so these names are its exception classes: catching
``ess_service_now_incident.AuthenticationError`` and
``ess_service_now.AuthenticationError`` is the same thing.
"""

from ess_service_now import (
    APIError,
    AuthenticationError,
    InputParseError,
    RecordNotFoundError,
    ServiceNowError,
)

ServiceNowIncidentError = ServiceNowError


class IncidentNotFoundError(RecordNotFoundError):
    """The requested incident does not exist."""


__all__ = [
    "APIError",
    "AuthenticationError",
    "IncidentNotFoundError",
    "InputParseError",
    "ServiceNowIncidentError",
]
