"""Phase 21 (N8): beneficiary feedback surveys -- built by the NGO admin,
answered in her app or with a field worker, anonymous to the NGO."""

from __future__ import annotations

import json

from django.db import connection

from momcare_platform.modules.pregnancy.community.tests.conftest import cid, patch, post, register, sync
from momcare_platform.modules.pregnancy.emergencies.tests.conftest import count_as, probe_role
from momcare_platform.modules.pregnancy.outreach.models import SurveyResponse

QUESTIONS = [
    {"code": "satisfied", "text": "How satisfied are you with the visits?", "type": "rating", "required": True},
    {"code": "again", "text": "Would you want another visit?", "type": "yes_no"},
    {"code": "best", "text": "What helped most?", "type": "choice", "choices": ["Advice", "Screening", "Referral"]},
    {"code": "comment", "text": "Anything else?", "type": "text"},
]


def _survey(client, field, *, open_it=True) -> str:
    created = post(
        client, "/api/ngo/surveys/", field.ngo_admin(), {"title": "Home visit feedback", "questions": QUESTIONS}
    )
    assert created.status_code == 201, created.content
    survey_id = created.json()["id"]
    if open_it:
        assert post(client, f"/api/ngo/surveys/{survey_id}/open/", field.ngo_admin()).status_code == 200
    return survey_id


def _linked_member(client, field) -> str:
    member_id = register(client, field.worker_auth())
    code = post(client, f"/api/ngo/field/members/{member_id}/link-code/", field.worker_auth()).json()["code"]
    assert post(client, "/api/my-community/link/", field.mother_auth(), {"code": code}).status_code == 201
    return member_id


def test_the_admin_builds_a_survey_and_its_questions_freeze_when_it_opens(client, field):
    assert (
        post(client, "/api/ngo/surveys/", field.coordinator_auth(), {"title": "x", "questions": QUESTIONS}).status_code
        == 403
    )
    assert (
        post(
            client,
            "/api/ngo/surveys/",
            field.ngo_admin(),
            {"title": "x", "questions": [{"code": "a", "text": "?", "type": "essay"}]},
        ).status_code
        == 400
    )
    survey_id = _survey(client, field, open_it=False)
    assert (
        patch(client, f"/api/ngo/surveys/{survey_id}/", field.ngo_admin(), {"title": "Visit feedback"}).status_code
        == 200
    )
    assert post(client, f"/api/ngo/surveys/{survey_id}/open/", field.ngo_admin()).status_code == 200
    frozen = patch(client, f"/api/ngo/surveys/{survey_id}/", field.ngo_admin(), {"questions": QUESTIONS[:1]})
    assert frozen.status_code == 409
    assert client.get("/api/ngo/surveys/", **field.coordinator_auth()).json()["count"] == 1
    assert client.get(f"/api/ngo/surveys/{survey_id}/", **field.ngo_two_admin()).status_code == 404
    assert post(client, f"/api/ngo/surveys/{survey_id}/close/", field.ngo_admin()).status_code == 200
    assert post(client, f"/api/ngo/surveys/{survey_id}/close/", field.ngo_admin()).status_code == 409


def test_she_answers_in_her_app_once_and_anonymously(client, field):
    survey_id = _survey(client, field)
    assert client.get("/api/my-surveys/", **field.mother_auth()).json()["count"] == 0  # not linked yet
    member_id = _linked_member(client, field)
    listed = client.get("/api/my-surveys/", **field.mother_auth()).json()
    assert [s["id"] for s in listed["results"]] == [survey_id]
    assert listed["results"][0]["answered"] is False and listed["results"][0]["anonymous"] is True
    answer = {"client_id": cid(), "answers": {"satisfied": 4, "again": True, "comment": "Kind worker"}}
    first = post(client, f"/api/my-surveys/{survey_id}/responses/", field.mother_auth(), answer)
    assert first.status_code == 201, first.content
    replay = post(client, f"/api/my-surveys/{survey_id}/responses/", field.mother_auth(), answer)
    assert replay.status_code == 200 and replay.json()["status"] == "duplicate"
    second = post(
        client, f"/api/my-surveys/{survey_id}/responses/", field.mother_auth(), {**answer, "client_id": cid()}
    )
    assert second.status_code == 409 and second.json()["code"] == "already_answered"
    assert client.get("/api/my-surveys/", **field.mother_auth()).json()["results"][0]["answered"] is True
    # Nothing in the stored response says who she is.
    stored = SurveyResponse.objects.get()
    row = json.dumps({f.name: str(getattr(stored, f.attname)) for f in SurveyResponse._meta.concrete_fields})
    for secret in (member_id, str(field.mother.pk), field.mother.email, "Shazia"):
        assert secret not in row
    bad = post(
        client,
        f"/api/my-surveys/{survey_id}/responses/",
        field.mother_auth(),
        {"client_id": cid(), "answers": {"satisfied": 9}},
    )
    assert bad.status_code in (400, 409)


def test_a_field_worker_records_an_answer_with_her(client, field):
    survey_id = _survey(client, field)
    headers = field.worker_auth()
    member_id = register(client, headers)
    bootstrap = client.get("/api/ngo/field/bootstrap/", **headers).json()
    assert [s["id"] for s in bootstrap["surveys"]] == [survey_id]
    item = {
        "type": "survey_response",
        "client_id": cid(),
        "survey": survey_id,
        "member": member_id,
        "answers": {"satisfied": 5},
    }
    results = sync(client, headers, [item, {**item, "client_id": cid()}]).json()["results"]
    assert [r["status"] for r in results] == ["created", "rejected"]
    assert results[1]["errors"]["code"] == "already_answered"
    assert sync(client, headers, [item]).json()["results"][0]["status"] == "duplicate"
    assert SurveyResponse.objects.get().channel == "field_worker"


def test_results_suppress_small_counts_and_free_text_is_for_the_admin_only(client, field):
    survey_id = _survey(client, field)
    headers = field.coordinator_auth()
    members = [register(client, headers, name=f"Woman {chr(65 + i)}") for i in range(6)]
    items = [
        {
            "type": "survey_response",
            "client_id": cid(),
            "survey": survey_id,
            "member": member_id,
            "answers": {"satisfied": 5 if i < 5 else 2, "again": i < 2, "comment": f"Note {i}"},
        }
        for i, member_id in enumerate(members)
    ]
    assert sync(client, headers, items).json()["counts"]["created"] == 6
    admin = client.get(f"/api/ngo/surveys/{survey_id}/results/", **field.ngo_admin()).json()
    assert admin["responses"] == 6
    satisfied = next(q for q in admin["questions"] if q["code"] == "satisfied")
    # Review batch 36: 5 and "<5" beside 6 answers gave the hidden one away (and
    # so did the mean): the 5 is withheld with it.
    assert satisfied["counts"] == {"1": 0, "2": "<5", "3": 0, "4": 0, "5": "withheld"}
    assert satisfied["mean"] is None
    again = next(q for q in admin["questions"] if q["code"] == "again")
    assert again["counts"] == {"yes": "<5", "no": "<5"}
    comment = next(q for q in admin["questions"] if q["code"] == "comment")
    assert len(comment["texts"]) == 6
    coordinator = client.get(f"/api/ngo/surveys/{survey_id}/results/", **field.coordinator_auth()).json()
    assert next(q for q in coordinator["questions"] if q["code"] == "comment")["texts"] is None


def test_survey_tables_are_the_ngos_only(client, field):
    survey_id = _survey(client, field)
    member_id = register(client, field.worker_auth())
    sync(
        client,
        field.worker_auth(),
        [
            {
                "type": "survey_response",
                "client_id": cid(),
                "survey": survey_id,
                "member": member_id,
                "answers": {"satisfied": 3},
            }
        ],
    )
    with connection.cursor() as cursor:
        role = probe_role(cursor)
        for table in ("outreach_survey", "outreach_surveyresponse"):
            assert count_as(cursor, role, table, ngo=field.one.ngo.pk) == 1
            assert count_as(cursor, role, table, ngo=field.two.ngo.pk) == 0
            assert count_as(cursor, role, table, org=field.hospital.org.pk) == 0
            assert count_as(cursor, role, table) == 0


def test_list_query_counts_are_fixed(client, field):
    """Every Phase 21 list answers in a fixed number of queries, whatever the
    number of rows (Phase 2 rule: paginate and prefetch in the database)."""
    from django.test.utils import CaptureQueriesContext  # noqa: PLC0415

    from momcare_platform.modules.pregnancy.community.tests.conftest import ACK, visit_item  # noqa: PLC0415

    survey_id = _survey(client, field)
    worker = field.worker_auth()
    admin = field.ngo_admin()
    hospital = field.hospital_admin()
    member_ids: list[str] = []

    def add_rows():
        member_id = register(client, worker, name=f"Woman {chr(65 + len(member_ids))}")
        member_ids.append(member_id)
        visit = visit_item(
            member_id,
            danger_signs=["swelling_face_hands_legs"],
            outcome="referral",
            referral={"to_organization": str(field.hospital.org.pk), "consent": ACK},
        )
        visit["screening"] = {"systolic_bp": 130, "diastolic_bp": 85}
        assert sync(client, worker, [visit]).json()["results"][0]["status"] == "created"
        sync(
            client,
            worker,
            [
                {
                    "type": "survey_response",
                    "client_id": cid(),
                    "survey": survey_id,
                    "member": member_id,
                    "answers": {"satisfied": 4},
                }
            ],
        )

    urls = [
        ("/api/ngo/community-members/", admin),
        ("/api/ngo/home-visits/", admin),
        ("/api/ngo/referrals/", admin),
        ("/api/ngo/tasks/?status=all", admin),
        ("/api/ngo/surveys/", admin),
        ("/api/ngo/field/bootstrap/", worker),
        ("/api/ngo/field/referrals/", worker),
        ("/api/community-referrals/", hospital),
    ]

    def counts():
        out = []
        for url, headers in urls:
            # Warm the per-hospital caches (status, feature switches) first: a
            # cache miss is not a per-row query.
            client.get(url, **headers)
            with CaptureQueriesContext(connection) as ctx:
                assert client.get(url, **headers).status_code == 200, url
            out.append(len(ctx.captured_queries))
        return out

    add_rows()
    one = counts()
    for _ in range(3):
        add_rows()
    assert counts() == one, "a list must not query per row"
