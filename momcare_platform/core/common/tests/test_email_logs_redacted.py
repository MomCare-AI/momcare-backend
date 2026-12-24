"""Email contents stay out of the logs (13 Dec 2026).

The worker's "Task received" line printed ``email.send``'s arguments -- the
whole message: a sign-up code, a password-reset or invitation link valid for
days, her address -- into the Railway logs, through the JSON formatter's copy
of Celery's log data. The task's printed arguments are now "(redacted)" on every
way it is sent, and the HTTPS backend shows a recipient as "d***@example.com".

24 Dec 2026: no log line names the subject either. Two family emails carry her
first name in theirs ("MomCare: <first name> may need you"), and every line
the backend wrote quoted it.
"""

from __future__ import annotations

import logging
import urllib.error
from email.message import Message
from io import BytesIO
from unittest.mock import patch

import pytest
from celery.app.amqp import AMQP
from celery.app.task import Context, Task
from django.core.mail import EmailMessage

from momcare_platform.core.common.email_backends import ResendHTTPEmailBackend, masked
from momcare_platform.core.common.mail import EmailOutcome, _send_inline, send_password_reset
from momcare_platform.core.common.tasks import REDACTED, enqueue, send_email_task
from momcare_platform.core.users.models import User

pytestmark = pytest.mark.django_db

SECRET_LINK = "https://momcare.test/reset/abc/secret-token-123"
ADDRESS = "mother@example.test"


@pytest.fixture
def recorded(settings):
    """Broker configured; record what each task would hand to the broker."""
    settings.BACKGROUND_JOBS_ENABLED = True
    sent: list[tuple[str, list, dict]] = []

    def record(self, args=None, kwargs=None, **options):
        sent.append((self.name, list(args or []), options))

    with patch.object(Task, "apply_async", record):
        yield sent


def _email_sends(sent):
    return [(args, options) for name, args, options in sent if name == "email.send"]


def test_a_queued_email_prints_no_arguments(recorded, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        enqueue(send_email_task, "Reset your password", f"Open {SECRET_LINK}", ADDRESS)

    [(args, options)] = _email_sends(recorded)
    # The worker still gets the real message ...
    assert args == ["Reset your password", f"Open {SECRET_LINK}", ADDRESS]
    # ... but what Celery prints in its logs and events is not it.
    assert options["argsrepr"] == REDACTED
    assert options["kwargsrepr"] == REDACTED


def test_a_password_reset_email_is_queued_redacted(recorded, django_capture_on_commit_callbacks):
    user = User.objects.create_user(email=ADDRESS, password="Str0ng!Passw0rd")
    with django_capture_on_commit_callbacks(execute=True):
        send_password_reset(user, SECRET_LINK)

    sends = _email_sends(recorded)
    assert sends
    for _args, options in sends:
        assert options["argsrepr"] == REDACTED
        assert options["kwargsrepr"] == REDACTED


def test_a_retry_is_sent_redacted_too(recorded):
    """Celery's autoretry re-sends the task from its request through
    ``signature.apply_async`` -- the task's own ``apply_async``."""
    request = Context(
        id="00000000-0000-0000-0000-000000000001",
        args=["Confirm your account", "Your code is 123456", ADDRESS],
        kwargs={},
        retries=0,
        delivery_info={},
        headers={},
    )
    signature = send_email_task.signature_from_request(request, retries=1, countdown=30)
    signature.apply_async()

    [(args, options)] = _email_sends(recorded)
    assert "Your code is 123456" in args[1]
    assert options["argsrepr"] == REDACTED
    assert options["kwargsrepr"] == REDACTED


def test_the_broker_message_header_carries_no_contents():
    """One level down: the message Celery builds -- whose ``argsrepr`` header is
    what the worker logs on receipt -- holds no part of the email."""
    app = send_email_task.app
    messages = []

    def capture(self, producer, name, message, **kwargs):
        messages.append(message)

    # The test settings run every task eagerly; Django's namespaced key is the
    # one Celery reads, so that is the one switched off for this send.
    previous = app.conf.CELERY_TASK_ALWAYS_EAGER
    app.conf.CELERY_TASK_ALWAYS_EAGER = False
    try:
        with patch.object(AMQP, "send_task_message", capture):
            send_email_task.apply_async(args=["Invitation", f"Open {SECRET_LINK}", ADDRESS])
    finally:
        app.conf.CELERY_TASK_ALWAYS_EAGER = previous

    [message] = messages
    printed = f"{message.headers.get('argsrepr')} {message.headers.get('kwargsrepr')}"
    assert SECRET_LINK not in printed
    assert ADDRESS not in printed
    assert message.headers["argsrepr"] == REDACTED


def test_masked_keeps_only_the_first_letter_and_domain():
    assert masked(["doctor@example.com", "a@b.org", "not-an-address"]) == ["d***@example.com", "a***@b.org", "***"]


def test_a_resend_refusal_logs_no_full_address(settings, caplog):
    settings.RESEND_API_KEY = "re_test_key"
    refusal = urllib.error.HTTPError(
        "https://api.resend.com/emails", 403, "Forbidden", Message(), BytesIO(b'{"message":"domain not verified"}')
    )
    message = EmailMessage(subject="Invitation", body=SECRET_LINK, from_email="x@momcare.test", to=[ADDRESS])
    with (
        caplog.at_level(logging.INFO, logger="momcare_platform.core.common.email_backends"),
        patch("urllib.request.urlopen", side_effect=refusal),
        pytest.raises(urllib.error.HTTPError),
    ):
        ResendHTTPEmailBackend().send_messages([message])

    text = caplog.text
    assert "domain not verified" in text  # the reason is still there
    assert "m***@example.test" in text
    assert ADDRESS not in text
    assert SECRET_LINK not in text


# -- no subject in a log line (24 Dec 2026) ----------------------------------

FIRST_NAME = "Zainabmarker"
FAMILY_SUBJECT = f"MomCare: {FIRST_NAME} may need you"


class _Accepted:
    """What ``urlopen`` hands back when Resend takes the message."""

    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _urlopen(outcome: str) -> dict:
    if outcome == "accepted":
        return {"return_value": _Accepted()}
    if outcome == "refused":
        body = BytesIO(b'{"message":"domain not verified"}')
        return {
            "side_effect": urllib.error.HTTPError("https://api.resend.com/emails", 403, "Forbidden", Message(), body)
        }
    return {"side_effect": urllib.error.URLError("timed out")}


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        ("accepted", "Resend accepted"),
        ("refused", "Resend refused"),
        ("unreachable", "Could not reach Resend"),
    ],
)
def test_no_backend_line_names_the_subject(settings, caplog, outcome, said):
    settings.RESEND_API_KEY = "re_test_key"
    message = EmailMessage(subject=FAMILY_SUBJECT, body="x", from_email="x@momcare.test", to=[ADDRESS])
    with (
        caplog.at_level(logging.INFO, logger="momcare_platform.core.common.email_backends"),
        patch("urllib.request.urlopen", **_urlopen(outcome)),
    ):
        sent = ResendHTTPEmailBackend(fail_silently=True).send_messages([message])

    text = caplog.text
    assert sent == (1 if outcome == "accepted" else 0)
    assert said in text  # the line is still written ...
    assert "m***@example.test" in text  # ... with what a delivery problem is diagnosed by
    assert FIRST_NAME not in text


def test_a_failed_send_logs_neither_the_subject_nor_the_address(caplog):
    with (
        caplog.at_level(logging.ERROR, logger="momcare_platform.core.common.mail"),
        patch("momcare_platform.core.common.mail.deliver_now", side_effect=OSError("connection reset")),
    ):
        outcome = _send_inline(FAMILY_SUBJECT, "x", ADDRESS)

    text = caplog.text
    assert outcome is EmailOutcome.FAILED
    assert "Failed to send an email" in text
    assert "connection reset" in text  # the cause is still there
    assert FIRST_NAME not in text
    assert ADDRESS not in text
