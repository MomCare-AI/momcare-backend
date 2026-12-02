"""Phase 13 operations: the escalation-heartbeat alarm, notification
retention, Sentry scrubbing and the slow-request log."""

from __future__ import annotations

import logging
import subprocess
import sys
from datetime import timedelta

import pytest
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone

from momcare_platform.core.common import heartbeat
from momcare_platform.core.common.request_logging import scrub_sentry_event
from momcare_platform.core.notifications.models import EmailOutbox, Notification
from momcare_platform.core.notifications.ops import check_heartbeats
from momcare_platform.core.notifications.retention import prune_read_notifications


@pytest.fixture
def ops_on(settings):
    settings.MOMCARE_OPS_ALERT_EMAIL = "ops@momcare.test"
    settings.MOMCARE_IS_PRODUCTION = True  # no test-inbox rule
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    cache.delete("heartbeat:escalation")
    return settings


@pytest.fixture
def loggers_on(monkeypatch):
    """Another test in the suite re-applies LOGGING (disable_existing_loggers),
    which disables loggers created before it; these two must be live to be read."""
    for name in ("momcare_platform.core.notifications.ops", "momcare_platform.slow_requests"):
        monkeypatch.setattr(logging.getLogger(name), "disabled", False)


def _stale(minutes: int) -> None:
    cache.set("heartbeat:escalation", (timezone.now() - timedelta(minutes=minutes)).isoformat())


# ── Heartbeat alarm ──────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_a_fresh_heartbeat_sends_nothing(ops_on, django_capture_on_commit_callbacks):
    heartbeat.beat(heartbeat.ESCALATION)
    with django_capture_on_commit_callbacks(execute=True):
        result = check_heartbeats()
    assert result["escalation"]["state"] == "ok" and not result["emailed"]
    assert not EmailOutbox.objects.exists() and not mail.outbox


@pytest.mark.django_db
def test_a_stale_escalation_emails_the_operator_once_per_cooldown(ops_on, django_capture_on_commit_callbacks):
    _stale(12)
    with django_capture_on_commit_callbacks(execute=True):
        first = check_heartbeats()
    assert first["emailed"] and first["outbox_status"] == "queued"
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["ops@momcare.test"]
    assert "escalation has stopped" in mail.outbox[0].subject
    assert "12 minutes ago" in mail.outbox[0].body
    with django_capture_on_commit_callbacks(execute=True):
        second = check_heartbeats()
    assert not second["emailed"] and second["outbox_status"] == "skipped_cooldown"
    assert len(mail.outbox) == 1
    row = EmailOutbox.objects.filter(audience="ops").order_by("created_at").first()
    assert row is not None
    assert row.organization_id is None and row.status == "sent"


@pytest.mark.django_db
def test_nine_minutes_is_not_yet_stale(ops_on):
    _stale(9)
    assert check_heartbeats()["escalation"]["state"] == "ok"
    assert not EmailOutbox.objects.exists()


@pytest.mark.django_db
def test_never_run_counts_as_stopped(ops_on, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        result = check_heartbeats()
    assert result["escalation"]["state"] == "never" and result["emailed"]
    assert "never run" in mail.outbox[0].body


@pytest.mark.django_db
def test_without_an_address_it_only_logs(ops_on, caplog, loggers_on):
    ops_on.MOMCARE_OPS_ALERT_EMAIL = ""
    _stale(30)
    with caplog.at_level(logging.ERROR):
        result = check_heartbeats()
    assert not result["emailed"] and not EmailOutbox.objects.exists()
    assert any("escalation is not running" in r.getMessage() for r in caplog.records)


@pytest.mark.django_db
def test_outside_production_without_a_test_inbox_nothing_is_sent(ops_on):
    ops_on.MOMCARE_IS_PRODUCTION = False
    ops_on.MOMCARE_TEST_INBOX = ""
    ops_on.EMAIL_BACKEND = "anymail.backends.resend.EmailBackend"
    _stale(30)
    assert check_heartbeats()["outbox_status"] == "skipped_disabled"


@pytest.mark.django_db
def test_the_command_exits_non_zero_when_stale(ops_on, django_capture_on_commit_callbacks):
    _stale(30)
    with pytest.raises(SystemExit) as stopped, django_capture_on_commit_callbacks(execute=True):
        call_command("check_heartbeats")
    assert stopped.value.code == 1
    heartbeat.beat(heartbeat.ESCALATION)
    call_command("check_heartbeats")  # fresh: returns normally


# ── Notification retention ───────────────────────────────────────────────────


@pytest.mark.django_db
def test_prune_removes_only_old_read_notifications(make_hospital):
    org = make_hospital("Retention Hospital")
    old = timezone.now() - timedelta(days=200)

    def make(*, read: bool, read_at=None, age_days: int = 200):
        row = Notification.objects.create(
            organization=org.org, recipient=org.admin, notification_type="alert_raised", message="Hello"
        )
        Notification.objects.filter(pk=row.pk).update(
            is_read=read, read_at=read_at, updated_at=timezone.now() - timedelta(days=age_days)
        )
        return row.pk

    old_read = make(read=True, read_at=old)
    old_read_no_stamp = make(read=True, read_at=None)
    old_unread = make(read=False)
    recent_read = make(read=True, read_at=timezone.now() - timedelta(days=3), age_days=3)
    assert prune_read_notifications(days=180, dry_run=True) == 2
    assert Notification.objects.count() == 4
    call_command("prune_notifications", "--days", "180")
    left = set(Notification.objects.values_list("pk", flat=True))
    assert left == {old_unread, recent_read}
    assert old_read not in left and old_read_no_stamp not in left


# ── Sentry ───────────────────────────────────────────────────────────────────


def test_sentry_events_lose_bodies_locals_headers_and_sql_details():
    event = {
        "request": {
            "url": "https://api.momcare.solutions/api/patients/?search=Ayesha",
            "query_string": "search=Ayesha",
            "data": {"first_name": "Ayesha", "national_id": "3520212345671"},
            "cookies": {"momcare_refresh": "secret"},
            "headers": {"Authorization": "Bearer abc", "User-Agent": "okhttp", "X-Forwarded-For": "1.2.3.4"},
            "env": {"REMOTE_ADDR": "1.2.3.4"},
        },
        "exception": {
            "values": [
                {
                    "type": "IntegrityError",
                    "value": 'duplicate key value violates unique constraint "x"\nDETAIL:  Key (national_id)=(352021)',
                    "stacktrace": {"frames": [{"function": "post", "vars": {"data": {"first_name": "Ayesha"}}}]},
                }
            ]
        },
        "breadcrumbs": {"values": [{"category": "query", "message": "SELECT 1", "data": {"params": ["Ayesha"]}}]},
        "extra": {"patient": "Ayesha"},
        "user": {"id": "42", "email": "a@b.c", "ip_address": "1.2.3.4"},
        "logentry": {"message": "failed for %s", "params": ["Ayesha"]},
    }
    scrubbed = scrub_sentry_event(event, None)
    text = str(scrubbed)
    assert "Ayesha" not in text and "352021" not in text and "secret" not in text and "Bearer" not in text
    assert scrubbed["request"]["url"] == "https://api.momcare.solutions/api/patients/"
    assert scrubbed["request"]["headers"] == {"User-Agent": "okhttp"}
    assert scrubbed["user"] == {"id": "42"}
    assert "vars" not in scrubbed["exception"]["values"][0]["stacktrace"]["frames"][0]
    assert scrubbed["exception"]["values"][0]["value"].endswith("[detail removed]")


def test_the_production_sentry_options_are_accepted_by_the_installed_sdk():
    """The SDK is 3.x; 2.x options such as send_default_pii raise TypeError at
    start-up -- which is what the old settings would have done with a DSN set."""
    code = (
        "import django, os;"
        "os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.test');"
        "django.setup();"
        "import sentry_sdk;"
        "from momcare_platform.core.common.observability import sentry_options;"
        "sentry_sdk.init(dsn='https://key@o0.ingest.sentry.io/1', **sentry_options(environment='test'));"
        "c = sentry_sdk.get_client().options;"
        "assert c['data_collection']['http_bodies'] == [] and c['data_collection']['stack_frame_variables'] is False;"
        "print('ok')"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)  # noqa: S603
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().endswith("ok")


# ── Slow-request log ─────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_a_slow_request_is_logged_with_its_path_only(client, settings, caplog, loggers_on):
    settings.MOMCARE_SLOW_REQUEST_MS = 1  # everything is "slow"
    with caplog.at_level(logging.WARNING, logger="momcare_platform.slow_requests"):
        client.get("/health/?search=Ayesha")
    slow = [r for r in caplog.records if r.name == "momcare_platform.slow_requests"]
    assert slow
    assert slow[0].path == "/health/"
    assert "Ayesha" not in slow[0].getMessage()


@pytest.mark.django_db
def test_a_fast_request_is_not_logged_as_slow(client, settings, caplog, loggers_on):
    settings.MOMCARE_SLOW_REQUEST_MS = 60_000
    with caplog.at_level(logging.WARNING, logger="momcare_platform.slow_requests"):
        client.get("/health/")
    assert not [r for r in caplog.records if r.name == "momcare_platform.slow_requests"]


@pytest.mark.django_db
def test_connections_run_without_jit():
    """Phase 13: JIT compilation cost ~110 ms per patient-list request."""
    from django.db import connection  # noqa: PLC0415

    with connection.cursor() as cursor:
        cursor.execute("SHOW jit")
        assert cursor.fetchone()[0] == "off"
