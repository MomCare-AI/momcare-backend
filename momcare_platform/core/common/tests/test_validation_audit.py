"""The 10 Dec 2026 validation audit: fields the API took with no rule at all.

A consent, a hospital's founding and a clinician's first year of practice had any date,
2099 included; a band's due-back date could already be past; notes, reasons and
templates had no length cap. Each rule is checked on the serializer that writes it.
"""

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from momcare_platform.core.ai.api.serializers import (
    AISummaryTemplateSerializer,
    SummaryTemplateReviewRequestSerializer,
)
from momcare_platform.core.common.validators import (
    LONG_TEXT_MAX,
    NOTE_MAX,
    REASON_MAX,
    check_not_future,
    check_not_past,
    check_text_length,
)
from momcare_platform.core.monitoring.api.serializers import (
    CombinedMonitoringSerializer,
    MonitoringNoteSerializer,
    NoteTemplateSerializer,
)
from momcare_platform.core.organization.api.serializers import (
    OrganizationDeactivationRequestCreateSerializer,
    OrganizationSerializer,
)
from momcare_platform.core.patients.api.serializers import (
    PatientCreateSerializer,
    PatientDetailSerializer,
    PregnancySerializer,
    PregnancyWriteSerializer,
)
from momcare_platform.core.staff.api.serializers import StaffProfileUpdateSerializer, StaffUpdateSerializer

FAR_FUTURE = (timezone.localdate() + timedelta(days=400)).isoformat()
TOMORROW = (timezone.localdate() + timedelta(days=1)).isoformat()
LAST_YEAR = (timezone.localdate() - timedelta(days=365)).isoformat()


def test_text_length():
    assert check_text_length("a" * 10, 10) == "a" * 10
    assert check_text_length("", 10) == ""
    assert check_text_length(None, 10) is None
    with pytest.raises(Exception, match="10 characters or fewer"):
        check_text_length("a" * 11, 10)


def test_not_future_and_not_past_allow_one_day_for_a_hospital_ahead_of_utc():
    today = timezone.localdate()
    assert check_not_future(today + timedelta(days=1), "X") is not None
    with pytest.raises(Exception, match="cannot be in the future"):
        check_not_future(today + timedelta(days=2), "X")
    assert check_not_past(today - timedelta(days=1), "X") is not None
    with pytest.raises(Exception, match="cannot be in the past"):
        check_not_past(today - timedelta(days=2), "X")
    assert check_not_future(None, "X") is None


def _errors(serializer_class, field, value):
    serializer = serializer_class(data={field: value}, partial=True, context={})
    try:
        serializer.is_valid()
    except KeyError:
        # The whole-form check (which reads the request) runs only once every field has
        # passed, so reaching it means this field was accepted.
        return None
    return serializer.errors.get(field)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("serializer_class", "field"),
    [
        (PatientCreateSerializer, "consent_date"),
        (PatientDetailSerializer, "consent_date"),
        (StaffProfileUpdateSerializer, "practicing_since"),
        (StaffUpdateSerializer, "practicing_since"),
        (OrganizationSerializer, "established_date"),
    ],
)
def test_a_date_that_has_already_happened_cannot_be_in_the_future(serializer_class, field):
    assert "cannot be in the future" in str(_errors(serializer_class, field, FAR_FUTURE))
    assert _errors(serializer_class, field, LAST_YEAR) is None
    assert _errors(serializer_class, field, TOMORROW) is None  # a hospital ahead of UTC


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("serializer_class", "field", "limit"),
    [
        (PregnancySerializer, "notes", NOTE_MAX),
        (PregnancyWriteSerializer, "notes", NOTE_MAX),
        (MonitoringNoteSerializer, "note", NOTE_MAX),
        (CombinedMonitoringSerializer, "note", NOTE_MAX),
        (NoteTemplateSerializer, "content", NOTE_MAX),
        (OrganizationDeactivationRequestCreateSerializer, "reason", REASON_MAX),
        (AISummaryTemplateSerializer, "content", LONG_TEXT_MAX),
        (SummaryTemplateReviewRequestSerializer, "content", LONG_TEXT_MAX),
    ],
)
def test_free_text_has_a_length_cap(serializer_class, field, limit):
    assert f"{limit} characters or fewer" in str(_errors(serializer_class, field, "a" * (limit + 1)))
    assert f"{limit} characters or fewer" not in str(_errors(serializer_class, field, "a" * limit) or "")


@pytest.mark.django_db
def test_the_hospital_profile_refuses_a_founding_date_in_the_future(client, make_hospital, auth):
    hospital = make_hospital("Dated Hospital")
    response = client.patch(
        "/api/organization/me/",
        data=json.dumps({"established_date": FAR_FUTURE}),
        content_type="application/json",
        **auth(hospital.admin.email),
    )
    assert response.status_code == 400, response.content
    assert "cannot be in the future" in json.dumps(response.json())
