"""Review batch 61: the database refuses a status move the workflow never makes.

Failed before the fix: 0002's trigger froze the text only while a version was
not a draft, and put no rule on the status, so ``status='draft'`` reopened an
approved or published version, its text was changed, and it was published
again -- a consent text included, with wording nobody approved.
"""

from __future__ import annotations

import pytest
from django.db import transaction

from momcare_platform.core.content.models import ContentVersion
from momcare_platform.core.content.tests.test_phase20_content import CONSENT, post, publish_new, step, versions_url

pytestmark = pytest.mark.django_db

EMAIL = ("email_template", "password_reset")


def _refused(pk, **changes):
    with pytest.raises(Exception, match="cannot move"), transaction.atomic():
        ContentVersion.objects.filter(pk=pk).update(**changes)


def test_a_published_version_cannot_be_reopened_and_rewritten(client, root):
    version_id = publish_new(client, root, *EMAIL, {"subject": "Reset it", "body": "Use {links}"})
    _refused(version_id, status="draft")
    _refused(version_id, status="approved")
    assert ContentVersion.objects.get(pk=version_id).payload["subject"] == "Reset it"


def test_an_approved_consent_text_cannot_be_reopened(client, root):
    created = post(
        client,
        versions_url("consent_text", "family_alerts"),
        root,
        {"payload": CONSENT},
    )
    assert created.status_code == 201, created.content
    version_id = created.json()["id"]
    for name in ("submit", "approve"):
        assert step(client, root, "consent_text", "family_alerts", version_id, name).status_code == 200
    _refused(version_id, status="draft")
    _refused(version_id, status="submitted")


def test_the_workflow_moves_still_pass(client, root):
    version_id = publish_new(client, root, *EMAIL, {"subject": "Reset it", "body": "Use {links}"})
    assert step(client, root, *EMAIL, version_id, "retire").status_code == 200
    assert step(client, root, *EMAIL, version_id, "publish").status_code == 200  # republish
    assert ContentVersion.objects.get(pk=version_id).status == "published"
