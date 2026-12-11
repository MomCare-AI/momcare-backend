"""The donor and impact report (Phase 22, design N6): de-identified counts with
the "<5" rule, SDG 3.1 as context only, programme scope, a fixed number of
queries, and the PDF / CSV exports."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.ngo.tests.fixtures import CLINICAL_KEYS, keys_in, punjab
from momcare_platform.modules.pregnancy.community.tests.conftest import (
    ACK,
    cid,
    post,
    register,
    sync,
    visit_item,
)
from momcare_platform.modules.pregnancy.outreach import impact
from momcare_platform.modules.pregnancy.outreach.models import HealthCamp, Programme, Survey

pytestmark = pytest.mark.django_db

URL = "/api/ngo/reports/impact/"
# Identity or record keys that must never appear in a donor report.
IDENTITY_KEYS = {
    "name",
    "phone",
    "email",
    "member",
    "member_id",
    "id",
    "case_id",
    "band_id",
    "serial_number",
    "client_id",
    "respondent_key",
    "texts",
    "village",
    "user",
}


def _women(client, field, n: int, *, prefix: str = "Woman") -> list[str]:
    """``n`` women registered and visited by the field worker (one visit
    each, with a screening)."""
    headers = field.worker_auth()
    ids = []
    for i in range(n):
        member_id = register(client, headers, name=f"{prefix} {chr(65 + i)} Bibi", phone=f"0321{i:07d}")
        visit = visit_item(member_id=member_id, screening={"systolic_bp": 150, "diastolic_bp": 95})
        assert sync(client, headers, [visit]).json()["results"][0]["status"] == "created"
        ids.append(member_id)
    return ids


def test_people_counts_suppress_one_to_four(client, field):
    _women(client, field, 3)
    report = client.get(URL, **field.ngo_admin()).json()
    assert report["reach"]["women_reached"] == "<5"
    assert report["home_visits"]["visits"] == "<5"
    assert report["screenings"]["out_of_range"] == "<5"
    # A share is never given when it could be read back to a small cell.
    assert report["screenings"]["out_of_range_percent"] is None
    _women(client, field, 3, prefix="Other")
    report = client.get(URL, **field.ngo_admin()).json()
    assert report["reach"]["women_reached"] == 6 and report["home_visits"]["visits"] == 6
    assert report["screenings"]["screenings"] == 6 and report["screenings"]["out_of_range_percent"] == 100.0


def test_shares_are_given_only_when_both_parts_are_safe():
    assert impact.share(0, 40) == 0.0
    assert impact.share(2, 40) is None  # "5 %" of 40 would give the 2 back
    assert impact.share(5, 4) is None
    assert impact.share(10, 40) == 25.0


def test_sdg_31_is_context_and_its_indicators_are_not_computable(client, field):
    report = client.get(URL, **field.coordinator_auth()).json()
    sdg = report["sdg_context"]
    assert "less than 70 per 100,000 live births" in sdg["target"]
    assert {(i["code"], i["status"]) for i in sdg["indicators"]} == {
        ("3.1.1", "not_computable"),
        ("3.1.2", "not_computable"),
    }
    assert all(i["reason"] for i in sdg["indicators"])
    assert "not a measure of it" in sdg["how_this_report_relates"]


def test_the_report_carries_no_identity_and_no_clinical_record(client, field):
    ids = _women(client, field, 6, prefix="Shazia")
    post(
        client,
        "/api/ngo/referrals/",
        field.coordinator_auth(),
        {"member": ids[0], "to_organization": str(field.hospital.org.pk), "consent": ACK, "note": "Fever"},
    )
    survey = Survey.objects.create(
        ngo=field.one.ngo,
        title="Home visit feedback",
        status=Survey.STATUS_OPEN,
        questions=[
            {"code": "satisfied", "text": "How satisfied are you?", "type": "rating"},
            {"code": "comment", "text": "Anything to change?", "type": "text"},
        ],
    )
    for member_id in ids:
        sync(
            client,
            field.worker_auth(),
            [
                {
                    "type": "survey_response",
                    "client_id": cid(),
                    "survey": str(survey.pk),
                    "member": member_id,
                    "answers": {"satisfied": 4, "comment": "Secret free text from Shazia"},
                }
            ],
        )
    body = client.get(URL, **field.ngo_admin()).json()
    text = json.dumps(body)
    assert "Shazia" not in text and "0321" not in text and "Secret free text" not in text
    assert keys_in(body) & (IDENTITY_KEYS | CLINICAL_KEYS) == set(), keys_in(body) & (IDENTITY_KEYS | CLINICAL_KEYS)
    ratings = body["surveys"]["results"][0]
    assert ratings["responses"] == 6 and ratings["ratings"][0]["mean_out_of_5"] == 4.0
    assert body["referrals"]["sent"] == "<5"


def test_a_programme_scope_narrows_what_can_be_attributed_and_says_so(client, field):
    programme = Programme.objects.create(
        ngo=field.one.ngo, name="Safe Motherhood 2027", starts_on=timezone.localdate()
    )
    now = timezone.now()
    camp = HealthCamp.objects.create(
        ngo=field.one.ngo,
        programme=programme,
        title="Programme camp",
        starts_at=now - timedelta(hours=1),
        ends_at=now + timedelta(hours=3),
        admin1=punjab(),
        address="School",
        status=HealthCamp.STATUS_COMPLETED,
        actual_attendance=40,
    )
    _women(client, field, 2)
    post(
        client,
        f"/api/ngo/camps/{camp.pk}/screenings/",
        field.ngo_admin(),
        {
            "items": [
                {
                    "client_id": cid(),
                    "walk_in": True,
                    "measured_at": now.isoformat(),
                    "systolic_bp": 120,
                    "diastolic_bp": 80,
                }
                for _ in range(5)
            ]
        },
    )
    scoped = client.get(f"{URL}?programme={programme.pk}", **field.ngo_admin()).json()
    assert scoped["programme"] == {"title": "Safe Motherhood 2027", "funder": None}
    assert scoped["screenings"]["scope"] == "programme" and scoped["screenings"]["screenings"] == 5
    assert scoped["screenings"]["at_home_visits"] == 0
    assert scoped["camps"]["held"] == 1 and scoped["camps"]["attendance"] == 40
    assert scoped["home_visits"]["scope"] == "ngo" and scoped["emergencies"]["scope"] == "ngo"
    whole = client.get(URL, **field.ngo_admin()).json()
    assert whole["screenings"]["screenings"] == 7 and whole["screenings"]["scope"] == "ngo"
    # Another NGO's programme, or a malformed id, is not found.
    other = Programme.objects.create(ngo=field.two.ngo, name="Theirs", starts_on=timezone.localdate())
    assert client.get(f"{URL}?programme={other.pk}", **field.ngo_admin()).status_code == 404
    assert client.get(f"{URL}?programme=nope", **field.ngo_admin()).status_code == 404


def test_supplies_are_quantities_and_never_suppressed(client, field):
    headers = field.ngo_admin()
    item = post(
        client, "/api/ngo/supplies/", headers, {"name": "Calcium 500 mg", "category": "calcium", "unit": "tablet"}
    ).json()
    post(client, f"/api/ngo/supplies/{item['id']}/movements/", headers, {"kind": "receive", "quantity": 100})
    member_id = register(client, field.worker_auth())
    post(
        client,
        f"/api/ngo/supplies/{item['id']}/movements/",
        headers,
        {"kind": "distribute", "quantity": 3, "member": member_id},
    )
    report = client.get(URL, **headers).json()
    assert report["supplies"]["handed_out"] == [
        {"item": "Calcium 500 mg", "category": "calcium", "unit": "tablet", "quantity": 3}
    ]


def test_the_query_count_is_fixed(client, field):
    def count():
        with CaptureQueriesContext(connection) as captured:
            assert client.get(URL, **field.ngo_admin()).status_code == 200
        return len(captured)

    _women(client, field, 2)
    small = count()
    _women(client, field, 6, prefix="More")
    assert count() == small


def test_exports_and_access(client, field):
    _women(client, field, 5)
    headers = field.coordinator_auth()
    pdf = client.get(f"{URL}export/?format=pdf", **headers)
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF") and "attachment" in pdf["Content-Disposition"]
    csv_file = client.get(f"{URL}export/?format=csv", **headers)
    assert csv_file.status_code == 200 and csv_file["Content-Type"].startswith("text/csv")
    lines = csv_file.content.decode().splitlines()
    assert lines[0] == "section,measure,value" and any(line.startswith("reach,women_reached,5") for line in lines)
    assert client.get(f"{URL}export/?format=xml", **headers).status_code == 400
    assert client.get(f"{URL}?from=2026-13-01", **headers).status_code == 400
    assert client.get(f"{URL}?to=9999-12-31", **headers).status_code == 400  # overflowed: a 500
    for other in (field.worker_auth(), field.hospital_admin(), field.mother_auth()):
        assert client.get(URL, **other).status_code == 403
    # Another NGO's report knows nothing of these women.
    assert client.get(URL, **field.ngo_two_admin()).json()["reach"]["women_reached"] == 0


def test_a_formula_looking_title_is_escaped_in_the_csv(client, field):
    survey = Survey.objects.create(
        ngo=field.one.ngo,
        title="=HYPERLINK(1)",
        status=Survey.STATUS_OPEN,
        questions=[{"code": "satisfied", "text": "Rate us", "type": "rating"}],
    )
    member_id = register(client, field.worker_auth())
    sync(
        client,
        field.worker_auth(),
        [
            {
                "type": "survey_response",
                "client_id": cid(),
                "survey": str(survey.pk),
                "member": member_id,
                "answers": {"satisfied": 5},
            }
        ],
    )
    body = client.get(f"{URL}export/?format=csv", **field.ngo_admin()).content.decode()
    assert "'=HYPERLINK(1)" in body and "\n=HYPERLINK" not in body
