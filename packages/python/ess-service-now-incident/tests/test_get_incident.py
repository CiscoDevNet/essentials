"""Unit tests for get_incident with a mocked ServiceNowSession."""

from unittest.mock import MagicMock, patch

import pytest
from ess_service_now import RecordNotFoundError
from ess_service_now_incident.client import DEFAULT_PROFILE_DIR, get_incident
from ess_service_now_incident.exceptions import (
    IncidentNotFoundError,
    InputParseError,
    ServiceNowIncidentError,
)

_INSTANCE = "example.service-now.com"
_INCIDENT = {
    "number": "INC0000001",
    "sys_id": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
    "short_description": "Example short description",
    "description": "Full description here.",
}
_FIELDS = ("description", "short_description", "number", "sys_id")
_PATCH_TARGET = "ess_service_now_incident.client.ServiceNowSession"


def _session() -> MagicMock:
    session = MagicMock()
    session.__enter__.return_value = session
    session.table_get.return_value = _INCIDENT
    session.table_query.return_value = [_INCIDENT]
    return session


class TestGetIncidentSuccess:
    def test_number_queries_the_incident_table(self):
        session = _session()
        with patch(_PATCH_TARGET, return_value=session):
            result = get_incident("INC0000001", instance=_INSTANCE)
        assert result == _INCIDENT
        session.table_query.assert_called_once_with(
            "incident",
            "number=INC0000001",
            fields=_FIELDS,
            limit=1,
            display_value="false",
        )

    def test_url_reads_by_sys_id_on_the_url_host(self):
        session = _session()
        sys_id = _INCIDENT["sys_id"]
        url = f"https://acme.service-now.com/now/sow/record/incident/{sys_id}"
        with patch(_PATCH_TARGET, return_value=session) as session_cls:
            result = get_incident(url, instance=_INSTANCE)
        assert result == _INCIDENT
        assert session_cls.call_args.args == ("acme.service-now.com",)
        session.table_get.assert_called_once_with(
            "incident", _INCIDENT["sys_id"], fields=_FIELDS, display_value="false"
        )

    def test_session_options_are_passed_through(self):
        with patch(_PATCH_TARGET, return_value=_session()) as session_cls:
            get_incident(
                "INC0000001",
                instance=_INSTANCE,
                headed=True,
                extra_auth_domains=("login.corp.example.net",),
            )
        kwargs = session_cls.call_args.kwargs
        assert kwargs["headed"] is True
        assert kwargs["profile_dir"] == DEFAULT_PROFILE_DIR
        assert kwargs["extra_auth_domains"] == ("login.corp.example.net",)

    def test_profile_dir_override(self, tmp_path):
        with patch(_PATCH_TARGET, return_value=_session()) as session_cls:
            get_incident("INC0000001", instance=_INSTANCE, profile_dir=tmp_path)
        assert session_cls.call_args.kwargs["profile_dir"] == tmp_path


class TestGetIncidentInstanceValidation:
    def test_rejects_non_servicenow_instance(self):
        with pytest.raises(InputParseError, match="not a ServiceNow domain"):
            get_incident("INC0000001", instance="evil.com")

    def test_requires_instance_for_bare_number(self):
        with pytest.raises(InputParseError, match="No ServiceNow instance"):
            get_incident("INC0000001")


class TestGetIncidentNotFound:
    def test_empty_number_query_raises_not_found(self):
        session = _session()
        session.table_query.return_value = []
        with (
            patch(_PATCH_TARGET, return_value=session),
            pytest.raises(IncidentNotFoundError, match="No incident found"),
        ):
            get_incident("INC0000001", instance=_INSTANCE)

    def test_missing_sys_id_raises_not_found(self):
        session = _session()
        session.table_get.side_effect = RecordNotFoundError("Not found")
        url = f"https://{_INSTANCE}/incident.do?sys_id={_INCIDENT['sys_id']}"
        with (
            patch(_PATCH_TARGET, return_value=session),
            pytest.raises(IncidentNotFoundError, match="No incident found"),
        ):
            get_incident(url)

    def test_not_found_is_an_incident_error(self):
        assert issubclass(IncidentNotFoundError, ServiceNowIncidentError)
