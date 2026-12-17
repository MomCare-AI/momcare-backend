"""Review batch 50: email subjects and retention bounds.

* An override's subject may not use a one-time link/code or a value that can
  span lines (a failed send logs the subject, and a line break fails every
  send); a filled subject with a line break falls back to the default.
* A retention period from the environment is held to the catalogue's bounds,
  like a console change (``MOMCARE_NOTIFICATION_RETENTION_DAYS=1`` pruned
  notifications the catalogue keeps at least 30 days).
"""

from __future__ import annotations

import pytest

from momcare_platform.core.common import email_templates, retention

pytestmark = pytest.mark.django_db


def _template_with(placeholder: str):
    return next(t for t in email_templates.TEMPLATES.values() if placeholder in t.placeholders)


@pytest.mark.parametrize("placeholder", ["link", "code", "address"])
def test_a_subject_may_not_carry_a_secret_or_multi_line_value(placeholder):
    template = _template_with(placeholder)
    body = " ".join("{" + n + "}" for n in template.placeholders)
    errors = email_templates.check(template, f"Hello {{{placeholder}}}", body)
    assert "subject" in errors, errors


def test_a_filled_subject_with_a_line_break_is_refused():
    template = _template_with("first_name")
    body = " ".join("{" + n + "}" for n in template.placeholders)
    context = dict.fromkeys(template.placeholders, "x")
    context["first_name"] = "Ayesha\nBcc: someone@example.com"
    with pytest.raises(email_templates.TemplateError):
        email_templates.render_text(template, "Hi {first_name}", body, context)


def test_an_environment_period_below_the_minimum_is_raised_to_it(settings):
    settings.MOMCARE_NOTIFICATION_RETENTION_DAYS = 1
    assert retention.effective("notifications_read") == 30
    row = next(r for r in retention.rows() if r["key"] == "notifications_read")
    assert row["value"] == 30
