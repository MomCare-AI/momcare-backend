"""A hospital answering a join request as production runs it: as a NOBYPASSRLS role.

Her account belongs to no hospital until one enrols her, so the ``users_user``
policy hides it from the hospital she asked. Joining the request to her account
therefore hid the request as well: the queue was empty and enrolling her
answered "Request not found". Ordinary tests connect as a BYPASSRLS role and
cannot see this.
"""

import pytest

from momcare_platform.conftest import DEFAULT_PASSWORD, with_onboarding_defaults
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.locations.services import ensure_default_location
from momcare_platform.core.ngo.tests.fixtures import MOTHER_PASSWORD, make_app_mother
from momcare_platform.core.patients.models import Patient, PatientJoinRequest
from momcare_platform.core.patients.tests.api.test_patient_address import ADDRESS
from momcare_platform.core.patients.tests.conftest import PROFILE_BODY
from momcare_platform.core.users.models import User
from momcare_platform.core.users.tests.test_login_under_rls import _become_app_role
from momcare_platform.core.users.tests.test_self_service_under_rls import _auth, _send

pytestmark = pytest.mark.django_db

REVIEW = "/api/patient-requests/"
EMAIL = "applicant@joinrls.test"


@pytest.fixture
def asked(client, make_hospital):
    """She signed up, filled in her profile and asked one of two hospitals, all under the restricted role."""
    hospital = make_hospital("RLS Join Hospital")
    other = make_hospital("RLS Other Hospital")
    ensure_default_location(hospital.org)
    ensure_default_location(other.org)
    make_app_mother(EMAIL)
    _become_app_role()
    her = _auth(client, EMAIL, MOTHER_PASSWORD)
    filled = _send(client, "patch", "/api/my-profile/", {"phone": "03001110009", **ADDRESS, **PROFILE_BODY}, her)
    assert filled.status_code == 200, filled.content[:300]
    sent = _send(client, "post", "/api/my-requests/", {"organization": str(hospital.org.id)}, her)
    assert sent.status_code == 201, sent.content[:300]
    return {
        "id": sent.json()["id"],
        "hers": her,
        "staff": _auth(client, hospital.admin.email, DEFAULT_PASSWORD),
        "other_staff": _auth(client, other.admin.email, DEFAULT_PASSWORD),
        "org": hospital.org,
    }


def _enrol(client, asked, headers):
    form = with_onboarding_defaults({"first_name": "Ayesha", **ADDRESS, "join_request": asked["id"]})
    return _send(client, "post", "/api/patients/", form, headers)


def test_the_hospital_sees_the_request_in_its_queue_and_opens_it(client, asked):
    queue = _send(client, "get", REVIEW, None, asked["staff"])
    assert queue.status_code == 200, queue.content[:300]
    assert [row["id"] for row in queue.json()["results"]] == [asked["id"]]
    assert queue.json()["results"][0]["applicant_email"] == EMAIL

    detail = _send(client, "get", f"{REVIEW}{asked['id']}/", None, asked["staff"])
    assert detail.status_code == 200, detail.content[:300]
    assert detail.json()["applicant_name"] == "Ayesha Bibi"


def test_the_hospital_enrols_her_from_the_request(client, asked):
    response = _enrol(client, asked, asked["staff"])

    assert response.status_code == 201, response.content[:300]
    with bypass_rls():
        account = User.objects.get(email=EMAIL)
        assert account.organization_id == asked["org"].id
        assert Patient.objects.get(pk=response.json()["id"]).user_id == account.pk
        assert PatientJoinRequest.objects.get(pk=asked["id"]).status == PatientJoinRequest.STATUS_APPROVED
    assert _enrol(client, asked, asked["staff"]).status_code == 409


def test_the_hospital_declines_the_request(client, asked):
    response = _send(client, "post", f"{REVIEW}{asked['id']}/reject/", {"note": "No beds."}, asked["staff"])

    assert response.status_code == 200, response.content[:300]
    mine = _send(client, "get", "/api/my-requests/", None, asked["hers"])
    assert "rejected" in mine.content.decode()


def test_another_hospital_never_reaches_the_request(client, asked):
    staff = asked["other_staff"]

    assert _send(client, "get", REVIEW, None, staff).json()["results"] == []
    assert _send(client, "get", f"{REVIEW}{asked['id']}/", None, staff).status_code == 404
    assert _send(client, "post", f"{REVIEW}{asked['id']}/reject/", {}, staff).status_code == 404
    assert _enrol(client, asked, staff).status_code == 404


@pytest.mark.parametrize("note", [None, 42])
def test_a_decline_note_that_is_null_or_not_text(client, asked, note):
    """null was the misleading 409 of a NOT NULL column; a number is not a note."""
    response = _send(client, "post", f"{REVIEW}{asked['id']}/reject/", {"note": note}, asked["staff"])

    if note is None:
        assert response.status_code == 200, response.content[:300]
        with bypass_rls():
            assert PatientJoinRequest.objects.get(pk=asked["id"]).decision_note == ""
    else:
        assert response.status_code == 400, response.content[:300]
