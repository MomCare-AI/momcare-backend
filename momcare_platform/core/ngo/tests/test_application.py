"""The public NGO application (Phase 10A): multipart, validated, private files."""

import pytest
from django.core import mail

from momcare_platform.core.media.models import MediaAsset
from momcare_platform.core.ngo.models import Ngo, NgoDocument, NgoServiceArea
from momcare_platform.core.ngo.tests.fixtures import application_form, district, png_file, punjab, sindh
from momcare_platform.core.users.models import User

pytestmark = pytest.mark.django_db

URL = "/api/ngo-applications/"


def submit(client, **overrides):
    return client.post(URL, data=application_form(**overrides))


def test_a_complete_application_is_pending_with_private_documents(client):
    lahore = district("Lahore")
    response = submit(
        client,
        admin2=str(lahore.pk),
        service_areas=f'[{{"admin1": {punjab().pk}, "admin2": {lahore.pk}}}, {{"admin1": {sindh().pk}}}]',
        ntn_document=png_file("ntn.png"),
    )
    assert response.status_code == 201, response.content
    body = response.json()
    assert body["status"] == "pending"
    assert sorted(body["documents"]) == ["authorization_letter", "ntn_document", "registration_certificate"]
    ngo = Ngo.objects.get(pk=body["id"])
    assert ngo.status == Ngo.STATUS_PENDING
    assert ngo.declaration_accepted_at is not None
    assert ngo.admin2 == lahore
    assert ngo.band_code == "RHT"
    # No account exists until the platform team verifies it.
    assert not User.objects.filter(email="zara@roshni.test").exists()
    assert NgoServiceArea.objects.filter(ngo=ngo).count() == 2
    docs = NgoDocument.objects.filter(ngo=ngo)
    assert {d.doc_type for d in docs} == {"registration_certificate", "authorization_letter", "ntn_document"}
    for doc in docs:
        asset = doc.asset
        # Private: no hospital, no owner -- only the platform bypass reaches it.
        assert asset.category == MediaAsset.CATEGORY_NGO_DOCUMENT
        assert asset.organization_id is None and asset.owner_id is None
        assert asset.attached_at is not None
    # No file URL anywhere in the answer.
    assert "url" not in response.content.decode()
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["zara@roshni.test"]
    assert "received" in mail.outbox[0].subject


def test_both_required_documents_are_required(client):
    form = application_form()
    form.pop("authorization_letter")
    response = client.post(URL, data=form)
    assert response.status_code == 400
    assert "authorization_letter" in response.json()
    assert not Ngo.objects.exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rep_national_id", "3520212345671"),  # CNIC without dashes
        ("rep_name", "..."),
        ("rep_email", "zara@roshni"),
        ("phone", "123"),
        ("website", "roshni.test"),
        ("registration_date", "2099-01-01"),
        ("registration_authority", "Ministry of Magic"),
        ("rep_designation", "Wizard"),
        ("service_areas", "[]"),
        ("service_areas", "not json"),
        ("declaration_accepted", "false"),
        ("admin1", "999999"),
    ],
)
def test_invalid_fields_are_refused(client, field, value):
    response = submit(client, **{field: value})
    assert response.status_code == 400, (field, response.content)
    assert not Ngo.objects.exists()


def test_a_district_must_be_in_the_province(client):
    karachi = district("Karachi", sindh())
    response = submit(client, admin2=str(karachi.pk))
    assert response.status_code == 400
    assert "admin2" in response.json()


def test_a_non_document_file_is_refused_and_nothing_is_saved(client):
    from django.core.files.uploadedfile import SimpleUploadedFile

    bad = SimpleUploadedFile("letter.png", b"MZ\x90\x00 not an image", content_type="image/png")
    response = submit(client, authorization_letter=bad)
    assert response.status_code == 400
    assert not Ngo.objects.exists()
    assert not MediaAsset.objects.filter(category=MediaAsset.CATEGORY_NGO_DOCUMENT).exists()


def test_the_representative_email_cannot_belong_to_an_account(client, make_hospital):
    hospital = make_hospital("Taken Hospital")
    response = submit(client, rep_email=hospital.admin.email)
    assert response.status_code == 400
    assert response.json()["code"] == "email_in_use"


def test_a_second_live_application_with_the_same_registration_is_refused(client):
    assert submit(client).status_code == 201
    response = submit(client, rep_email="other@roshni.test")
    assert response.status_code == 409
    assert response.json()["code"] == "duplicate_application"


def test_after_a_rejection_the_ngo_may_apply_again(client):
    assert submit(client).status_code == 201
    Ngo.objects.update(status=Ngo.STATUS_REJECTED)
    assert submit(client, rep_email="again@roshni.test").status_code == 201
