"""Phase 23 (design A1): plans, subscriptions, derived usage, invoices, and the
rule that billing never touches clinical care (X14)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from django.apps import apps
from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from momcare_platform.core.ai.models import AIUsageEvent
from momcare_platform.core.billing import usage as usage_module
from momcare_platform.core.billing.models import Invoice, Plan, Subscription
from momcare_platform.core.billing.tests.conftest import (
    CONSOLE,
    last_month_start,
    mother,
    patch,
    post,
    put,
    reading,
)
from momcare_platform.core.common.rls import bypass_rls
from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.core.organization.models import Organization
from momcare_platform.core.platform_admin.models import PlatformAuditLog

pytestmark = pytest.mark.django_db


def subscribe(client, root, org, *, plan_code="standard", status="active", **extra):
    return put(
        client,
        f"{CONSOLE}/hospitals/{org.pk}/subscription/",
        root,
        {"plan": plan_code, "status": status, **extra},
    )


# ── Plans ────────────────────────────────────────────────────────────────────


def test_a_platform_admin_creates_and_changes_a_plan_audited(client, root, platform_admin):
    body = {
        "code": "district",
        "name": "District hospital",
        "monthly_price": "40000.00",
        "included": {"readings": 50000, "staff_seats": 40},
        "unit_prices": {"readings": "0.5"},
        "feature_keys": ["nutrition", "appointments"],
    }
    created = post(client, f"{CONSOLE}/plans/", root, body)
    assert created.status_code == 201, created.content
    plan = created.json()
    assert plan["currency"] == "PKR" and plan["trial_days"] == 30
    changed = patch(client, f"{CONSOLE}/plans/{plan['id']}/", root, {"monthly_price": "45000", "is_active": False})
    assert changed.status_code == 200
    assert changed.json()["monthly_price"] == "45000.00" and changed.json()["is_active"] is False
    actions = list(
        PlatformAuditLog.objects.filter(target_type="plan", target_id=plan["id"]).values_list("action", flat=True)
    )
    assert sorted(actions) == ["plan.created", "plan.updated"]
    assert client.get(f"{CONSOLE}/plans/", **root).json()["count"] == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("included", {"beds": 10}),
        ("included", {"readings": 2.5}),
        ("unit_prices", {"readings": "-1"}),
        ("feature_keys", ["alerts"]),  # locked: in every plan, never sold
        ("feature_keys", ["teleportation"]),
        ("currency", "EUR"),
    ],
)
def test_a_plan_refuses_bad_counters_prices_and_features(client, root, field, value):
    body = {"code": "x", "name": "X", "monthly_price": "1", field: value}
    response = post(client, f"{CONSOLE}/plans/", root, body)
    assert response.status_code == 400
    assert field in response.json()


def test_plan_codes_are_unique_and_unknown_fields_refused(client, root, plan):
    assert (
        post(client, f"{CONSOLE}/plans/", root, {"code": "standard", "name": "Y", "monthly_price": "1"}).status_code
        == 400
    )
    response = post(client, f"{CONSOLE}/plans/", root, {"code": "y", "name": "Y", "monthly_price": "1", "tax": 5})
    assert response.status_code == 400 and "tax" in response.json()


# ── Subscriptions ────────────────────────────────────────────────────────────


def test_a_trial_gets_the_plans_trial_length_and_the_console_compares_features(
    client, root, plan, make_hospital, platform_admin
):
    hospital = make_hospital("Trial Maternity")
    response = subscribe(client, root, hospital.org, status="trialing", billing_email=" Billing@Trial.TEST ")
    assert response.status_code == 200, response.content
    body = response.json()
    assert body["status"] == "trialing"
    assert body["trial_ends_on"] == str(timezone.now().date() + timedelta(days=30))
    assert body["billing_email"] == "billing@trial.test"
    assert body["features"]["in_plan"] == ["appointments", "nutrition"]
    assert "ai_summary" in body["features"]["switched_on_outside_plan"]
    assert PlatformAuditLog.objects.filter(action="subscription.created", organization=hospital.org).count() == 1
    detail = client.get(f"{CONSOLE}/hospitals/{hospital.org.pk}/subscription/", **root).json()
    assert detail["usage"]["month"] == timezone.now().strftime("%Y-%m")
    assert {row["metric"] for row in detail["usage"]["against_plan"]} == set(usage_module.METRICS)


def test_a_retired_plan_cannot_be_newly_assigned(client, root, plan, make_hospital):
    hospital = make_hospital("Retired Plan Maternity")
    Plan.objects.filter(pk=plan.pk).update(is_active=False)
    response = subscribe(client, root, hospital.org)
    assert response.status_code == 400 and "plan" in response.json()


def test_the_hospital_admin_reads_its_subscription_without_the_consoles_note(
    client, root, plan, make_hospital, make_staff, auth
):
    hospital = make_hospital("Reader Maternity")
    subscribe(client, root, hospital.org, notes="Paid late twice; call the owner first.")
    body = client.get("/api/organization/me/subscription/", **auth(hospital.admin.email)).json()
    assert body["plan"]["code"] == "standard"
    assert "notes" not in body and "features" not in body
    assert "never limits clinical care" in body["enforcement"]
    nurse = make_staff(hospital.org, settings.ROLE_NURSE, "nurse@reader.test")
    assert client.get("/api/organization/me/subscription/", **auth(nurse.email)).status_code == 403
    other = make_hospital("No Plan Maternity")
    unsubscribed = client.get("/api/organization/me/subscription/", **auth(other.admin.email)).json()
    assert unsubscribed["subscription"] is None
    assert unsubscribed["usage"]["month"] == timezone.now().strftime("%Y-%m")


# ── Usage ────────────────────────────────────────────────────────────────────


def test_usage_is_derived_from_the_source_rows(make_hospital, make_staff):
    hospital = make_hospital("Usage Maternity")
    other = make_hospital("Other Usage Maternity")
    make_staff(hospital.org, settings.ROLE_NURSE, "nurse@usage.test")
    patient = mother(hospital.org)
    pregnancy = patient.current_pregnancy
    reading(pregnancy)
    reading(pregnancy)
    reading(pregnancy, source="device")
    reading(mother(other.org, first="Other").current_pregnancy)
    with bypass_rls():
        AIUsageEvent.objects.create(
            organization=hospital.org, feature="summary", model="m", ok=True, cost=Decimal("0.0012")
        )
        AIUsageEvent.objects.create(organization=hospital.org, feature="summary", model="m", ok=False)
        EmailOutbox.objects.create(
            organization=hospital.org,
            target_kind="alert",
            target_id=pregnancy.pk,
            audience="staff",
            dedupe_key="usage-test",
            status="sent",
        )
    month = usage_module.Month.of(timezone.now().date())
    with bypass_rls():
        result = usage_module.usage_for([hospital.org.pk, other.org.pk], month)
    usage = result[hospital.org.pk]
    assert usage["active_pregnancies"] == 1
    assert usage["readings"] == 3
    assert usage["readings_by_source"] == {"manual": 2, "device": 1, "lab_report": 0}
    assert usage["ai_calls"] == 2 and usage["ai_cost_usd"] == "0.00120000" and usage["ai_calls_without_cost"] == 1
    assert usage["emails"] == 1
    assert usage["staff_seats"] == 1
    assert result[other.org.pk]["readings"] == 1 and result[other.org.pk]["ai_cost_usd"] is None
    # Asked for one hospital only, the counters read that hospital's rows only
    # (the console runs under the bypass, where every hospital's rows are visible).
    with bypass_rls():
        alone = usage_module.usage_for([hospital.org.pk], month)
    assert list(alone) == [hospital.org.pk] and alone[hospital.org.pk] == usage


def test_last_months_readings_are_not_this_months(make_hospital):
    hospital = make_hospital("Months Maternity")
    pregnancy = mother(hospital.org).current_pregnancy
    reading(
        pregnancy,
        created_at=datetime.combine(last_month_start(), datetime.min.time(), tzinfo=UTC) + timedelta(hours=3),
    )
    reading(pregnancy)
    with bypass_rls():
        last = usage_module.usage_for([hospital.org.pk], usage_module.Month.of(last_month_start()))
        this = usage_module.usage_for([hospital.org.pk], usage_module.Month.of(timezone.now().date()))
    assert last[hospital.org.pk]["readings"] == 1 and this[hospital.org.pk]["readings"] == 1


def test_the_usage_page_costs_the_same_queries_for_one_hospital_or_three(client, root, make_hospital):
    make_hospital("Query One")
    with CaptureQueriesContext(connection) as one:
        assert client.get(f"{CONSOLE}/usage/", **root).status_code == 200
    make_hospital("Query Two")
    make_hospital("Query Three")
    with CaptureQueriesContext(connection) as three:
        body = client.get(f"{CONSOLE}/usage/", **root).json()
    assert body["count"] == 3
    assert len(three.captured_queries) == len(one.captured_queries)


def test_usage_refuses_a_future_or_malformed_month(client, root):
    future = (timezone.now().date().replace(day=1) + timedelta(days=40)).strftime("%Y-%m")
    assert client.get(f"{CONSOLE}/usage/?month={future}", **root).status_code == 400
    assert client.get(f"{CONSOLE}/usage/?month=2026-13", **root).status_code == 400


# ── Invoices ─────────────────────────────────────────────────────────────────


def _last_month_invoice(client, root, org):
    created = post(
        client,
        f"{CONSOLE}/invoices/",
        root,
        {"organization": str(org.pk), "month": last_month_start().strftime("%Y-%m")},
    )
    assert created.status_code == 201, created.content
    return created.json()


def test_an_invoice_freezes_usage_and_prices_when_issued(client, root, plan, make_hospital, auth):
    hospital = make_hospital("Invoice Maternity")
    subscribe(client, root, hospital.org)
    pregnancy = mother(hospital.org).current_pregnancy
    last_month = datetime.combine(last_month_start(), datetime.min.time(), tzinfo=UTC) + timedelta(days=2)
    for _ in range(5):
        reading(pregnancy, created_at=last_month)
    draft = _last_month_invoice(client, root, hospital.org)
    assert draft["status"] == "draft" and draft["frozen"] is False and draft["number"] is None
    # The draft is a live preview: 5 readings, 2 included, 3 x 15.50 above.
    assert draft["subtotal"] == "25046.50"
    issued = post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root)
    assert issued.status_code == 200, issued.content
    body = issued.json()
    assert body["status"] == "issued" and body["frozen"] is True
    assert body["number"].startswith(f"MC-{timezone.now().year}-")
    lines = {line["code"]: line for line in body["lines"]}
    assert lines["plan"]["amount"] == "25000.00"
    assert lines["readings"] == {**lines["readings"], "used": "5", "included": "2", "quantity": "3", "amount": "46.50"}
    assert body["usage"]["readings"] == 5
    # A late reading timed in that month changes nothing once issued.
    reading(pregnancy, created_at=last_month)
    again = client.get(f"{CONSOLE}/invoices/{draft['id']}/", **root).json()
    assert again["subtotal"] == "25046.50" and again["usage"]["readings"] == 5
    # The hospital's administrators are told (in-app).
    assert Notification.objects.filter(
        recipient=hospital.admin, notification_type=Notification.TYPE_INVOICE_ISSUED
    ).exists()
    assert PlatformAuditLog.objects.filter(target_type="invoice", target_id=draft["id"]).count() == 2
    # The hospital sees it; never a draft.
    mine = client.get("/api/organization/me/invoices/", **auth(hospital.admin.email)).json()
    assert [row["id"] for row in mine["results"]] == [draft["id"]]
    assert "issued_by" not in mine["results"][0]


def test_issuing_is_refused_mid_month_and_inside_the_trial(client, root, plan, make_hospital):
    hospital = make_hospital("Early Maternity")
    subscribe(client, root, hospital.org)
    this_month = post(
        client,
        f"{CONSOLE}/invoices/",
        root,
        {"organization": str(hospital.org.pk), "month": timezone.now().strftime("%Y-%m")},
    ).json()
    response = post(client, f"{CONSOLE}/invoices/{this_month['id']}/issue/", root)
    assert response.status_code == 409 and response.json()["code"] == "period_not_ended"
    trial = make_hospital("Trial Invoice Maternity")
    subscribe(client, root, trial.org, status="trialing")
    draft = _last_month_invoice(client, root, trial.org)
    response = post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root)
    assert response.status_code == 409 and response.json()["code"] == "in_trial"


def test_one_live_invoice_per_month_and_none_without_a_subscription(client, root, plan, make_hospital):
    hospital = make_hospital("Once Maternity")
    response = post(
        client,
        f"{CONSOLE}/invoices/",
        root,
        {"organization": str(hospital.org.pk), "month": last_month_start().strftime("%Y-%m")},
    )
    assert response.status_code == 409 and response.json()["code"] == "no_subscription"
    subscribe(client, root, hospital.org)
    first = _last_month_invoice(client, root, hospital.org)
    again = post(
        client,
        f"{CONSOLE}/invoices/",
        root,
        {"organization": str(hospital.org.pk), "month": last_month_start().strftime("%Y-%m")},
    )
    assert again.status_code == 409 and again.json()["code"] == "invoice_exists"
    assert post(client, f"{CONSOLE}/invoices/{first['id']}/void/", root, {"reason": "Wrong month"}).status_code == 200
    # A voided invoice can be replaced.
    _last_month_invoice(client, root, hospital.org)


def test_mark_paid_and_void_follow_the_status(client, root, plan, make_hospital):
    hospital = make_hospital("Paid Maternity")
    subscribe(client, root, hospital.org)
    invoice = _last_month_invoice(client, root, hospital.org)
    assert (
        post(client, f"{CONSOLE}/invoices/{invoice['id']}/mark-paid/", root, {"paid_reference": "x"}).status_code
        == 409
    )
    post(client, f"{CONSOLE}/invoices/{invoice['id']}/issue/", root)
    future = (timezone.now() + timedelta(days=2)).isoformat()
    bad = post(
        client, f"{CONSOLE}/invoices/{invoice['id']}/mark-paid/", root, {"paid_reference": "HBL-1", "paid_at": future}
    )
    assert bad.status_code == 400 and bad.json()["code"] == "invalid_paid_at"
    paid = post(client, f"{CONSOLE}/invoices/{invoice['id']}/mark-paid/", root, {"paid_reference": "HBL-TRX-88812"})
    assert paid.status_code == 200 and paid.json()["status"] == "paid"
    assert paid.json()["marked_paid_by"]["email"] == "root@momcare.test"
    refused = post(client, f"{CONSOLE}/invoices/{invoice['id']}/void/", root, {"reason": "Refund"})
    assert refused.status_code == 409 and refused.json()["code"] == "invalid_transition"
    assert post(client, f"{CONSOLE}/invoices/{invoice['id']}/void/", root, {}).status_code == 400


def test_the_invoice_pdf_leaves_by_a_signed_link_for_its_own_hospital_only(client, root, plan, make_hospital, auth):
    hospital = make_hospital("Pdf Maternity")
    subscribe(client, root, hospital.org)
    invoice = _last_month_invoice(client, root, hospital.org)
    draft_link = client.get(f"{CONSOLE}/invoices/{invoice['id']}/file-link/", **root)
    assert draft_link.status_code == 409 and draft_link.json()["code"] == "draft_has_no_file"
    post(client, f"{CONSOLE}/invoices/{invoice['id']}/issue/", root)
    link = client.get(f"/api/organization/me/invoices/{invoice['id']}/file-link/", **auth(hospital.admin.email))
    assert link.status_code == 200, link.content
    download = client.get(link.json()["url"])
    assert download.status_code == 200
    assert b"".join(download.streaming_content).startswith(b"%PDF")
    other = make_hospital("Nosy Maternity")
    headers = auth(other.admin.email)
    assert client.get(f"/api/organization/me/invoices/{invoice['id']}/", **headers).status_code == 404
    assert client.get(f"/api/organization/me/invoices/{invoice['id']}/file-link/", **headers).status_code == 404
    assert client.get("/api/organization/me/invoices/", **headers).json()["count"] == 0


def test_only_the_platform_admin_reaches_the_billing_console(client, make_hospital, auth):
    hospital = make_hospital("Console Door Maternity")
    headers = auth(hospital.admin.email)
    for url in ("/plans/", "/invoices/", "/usage/", f"/hospitals/{hospital.org.pk}/subscription/"):
        assert client.get(f"{CONSOLE}{url}", **headers).status_code == 403
        assert client.get(f"{CONSOLE}{url}").status_code == 401


def test_billing_payloads_carry_no_patient_or_clinical_data(client, root, plan, make_hospital):
    hospital = make_hospital("Keys Maternity")
    subscribe(client, root, hospital.org)
    patient = mother(hospital.org, first="Zarmeena")
    invoice = _last_month_invoice(client, root, hospital.org)
    post(client, f"{CONSOLE}/invoices/{invoice['id']}/issue/", root)
    for url in (f"/invoices/{invoice['id']}/", "/usage/", f"/hospitals/{hospital.org.pk}/subscription/"):
        text = client.get(f"{CONSOLE}{url}", **root).content.decode()
        assert "Zarmeena" not in text and str(patient.pk) not in text
        for key in ('"patient', '"pregnancy_id"', '"risk', '"alert', '"systolic'):
            assert key not in text


# ── X14: billing never touches clinical care ─────────────────────────────────


@pytest.mark.parametrize("billing_status", ["past_due", "cancelled"])
def test_no_billing_state_changes_any_clinical_endpoint(
    client, root, plan, make_hospital, make_staff, auth, billing_status
):
    hospital = make_hospital(f"Unpaid {billing_status} Maternity")
    provider = make_staff(hospital.org, settings.ROLE_PROVIDER, f"provider@{billing_status}.test")
    pregnancy = mother(hospital.org).current_pregnancy
    # Far over every soft limit, overdue and unpaid.
    Plan.objects.filter(pk=plan.pk).update(included={"readings": 0, "active_pregnancies": 0, "staff_seats": 0})
    subscribe(client, root, hospital.org, status=billing_status)
    reading(pregnancy)
    invoice = _last_month_invoice(client, root, hospital.org)
    post(client, f"{CONSOLE}/invoices/{invoice['id']}/issue/", root, {})
    Invoice.objects.filter(pk=invoice["id"]).update(due_on=timezone.now().date() - timedelta(days=60))

    headers = auth(provider.email)
    created = client.post(
        f"/api/pregnancies/{pregnancy.pk}/readings/",
        data=json.dumps({"systolic_bp": 182, "diastolic_bp": 121, "heart_rate": 118, "source": "manual"}),
        content_type="application/json",
        **headers,
    )
    assert created.status_code == 201, created.content
    assert created.json()["risk_level"] == "high"
    alert = apps.get_model("alerts", "Alert")
    assert alert.objects.filter(pregnancy=pregnancy).exclude(status="resolved").exists()
    assert client.get("/api/alerts/", **headers).status_code == 200
    assert client.get(f"/api/patients/{pregnancy.patient_id}/", **headers).status_code == 200
    hospital.org.refresh_from_db()
    assert hospital.org.status == Organization.STATUS_APPROVED and hospital.org.is_active
    assert Subscription.objects.get(organization=hospital.org).status == billing_status


def test_a_total_too_large_for_the_column_is_refused(client, root, plan, make_hospital):
    """1e12 or more overflowed numeric(14, 2): a 500 after the number was taken."""
    hospital = make_hospital("Huge Maternity")
    subscribe(client, root, hospital.org)
    plan.unit_prices = {"readings": "9999999999.99"}
    plan.included = {"readings": 0}
    plan.save()
    pregnancy = mother(hospital.org).current_pregnancy
    last_month = datetime.combine(last_month_start(), datetime.min.time(), tzinfo=UTC) + timedelta(days=2)
    for _ in range(101):
        reading(pregnancy, created_at=last_month)
    draft = _last_month_invoice(client, root, hospital.org)
    response = post(client, f"{CONSOLE}/invoices/{draft['id']}/issue/", root)
    assert response.status_code == 400, response.content
    assert response.json()["code"] == "too_large"
    assert client.get(f"{CONSOLE}/invoices/{draft['id']}/", **root).json()["number"] is None


def test_a_voided_draft_is_never_the_hospitals_to_read(client, root, plan, make_hospital, auth):
    """Never issued (no number, no lines): it was listed to the hospital and its
    PDF said "Invoice None"."""
    hospital = make_hospital("Voided Draft Maternity")
    subscribe(client, root, hospital.org)
    invoice = _last_month_invoice(client, root, hospital.org)
    assert post(client, f"{CONSOLE}/invoices/{invoice['id']}/void/", root, {"reason": "Wrong plan"}).status_code == 200
    headers = auth(hospital.admin.email)

    assert client.get("/api/organization/me/invoices/", **headers).json()["count"] == 0
    assert client.get(f"/api/organization/me/invoices/{invoice['id']}/file-link/", **headers).status_code == 404
    console_link = client.get(f"{CONSOLE}/invoices/{invoice['id']}/file-link/", **root)
    assert console_link.status_code == 409 and console_link.json()["code"] == "draft_has_no_file"
