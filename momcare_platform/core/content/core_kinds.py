"""The three content kinds whose defaults live in core (Phase 20, design A4).

- ``email_template``: the subject and body of each overridable email
  (``common/email_templates.py``). The alert, family and ops emails are not in
  that catalogue and are refused here by name (``locked``).
- ``consent_text``: **new versions only**. The code knows each purpose's
  version ids (``MOMCARE_CONSENT_TEXT_VERSIONS``) but not their wording, which
  has lived in the apps; a published version carries its own id and its
  wording in English and Urdu, is appended to the purpose's version list, and
  is never withdrawn or changed (a woman may have agreed to it).
- ``crisis_helpline``: per country (ISO alpha-2), the helplines her app shows
  after a self-harm answer (Phase 18 deferred them here). **No code default and
  no seed**: a helpline number is only ever shown once a platform admin has
  entered it, with where it was confirmed and when, and it has been approved
  -- an invented or stale crisis number is worse than none (her hospital's
  phone is always shown).
"""

from __future__ import annotations

import re

from django.conf import settings

from momcare_platform.core.common import email_templates
from momcare_platform.core.content.models import KIND_CONSENT, KIND_EMAIL, KIND_HELPLINE, ContentVersion
from momcare_platform.core.content.registry import Checker, ContentInvalid, ContentKind, KeyRefused, register

_VERSION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_PHONE = re.compile(r"^\+?[0-9][0-9 ()-]{1,28}[0-9]$")
CONSENT_TEXT_MAX = 20_000


class EmailTemplateKind(ContentKind):
    code = KIND_EMAIL
    label = "Email template"
    description = (
        "Subject and body of the transactional emails (invitations, password reset, verification, hospital and "
        "NGO decisions, her appointment reminder, support replies). Placeholders are a fixed list per email; "
        "the required ones (a link, a code, a reason) must stay. Alert, family and ops emails are locked."
    )
    fields = ("subject", "body")
    languages = ("en",)

    def keys(self) -> list[dict]:
        rows = [
            {
                "key": t.key,
                "label": t.label,
                "has_default": True,
                "locked": False,
                "placeholders": dict(t.placeholders),
                "required_placeholders": list(t.required),
            }
            for t in email_templates.TEMPLATES.values()
        ]
        rows += [
            {"key": key, "label": why, "has_default": False, "locked": True}
            for key, why in email_templates.LOCKED_EMAIL_KEYS.items()
        ]
        return rows

    def check_key(self, key: str) -> None:
        if key in email_templates.LOCKED_EMAIL_KEYS:
            raise KeyRefused(
                "locked",
                f"The wording of '{key}' is locked: {email_templates.LOCKED_EMAIL_KEYS[key]}",
            )
        if key not in email_templates.TEMPLATES:
            raise KeyRefused("unknown_key", f"There is no overridable email called '{key}'.")

    def default(self, key: str) -> dict | None:
        template = email_templates.TEMPLATES.get(key)
        return {"subject": template.subject, "body": template.body} if template else None

    def validate(self, payload, key: str, *, at_read: bool = False) -> dict:
        checker = Checker(payload, self.fields)
        template = email_templates.TEMPLATES.get(key)
        if template is None:
            raise ContentInvalid({"key": ["Not an overridable email."]})
        if checker.errors:
            raise ContentInvalid(checker.errors)
        subject, body = payload.get("subject"), payload.get("body")
        errors = email_templates.check(template, subject, body)
        if errors:
            raise ContentInvalid(errors)
        return {"subject": subject, "body": body}

    def render_test(self, payload: dict, key: str) -> None:
        template = email_templates.TEMPLATES[key]
        try:
            email_templates.render_text(template, payload.get("subject"), payload.get("body"), template.sample)
        except email_templates.TemplateError as exc:
            raise ContentInvalid(exc.errors) from exc

    def preview(self, payload: dict, key: str, *, language: str | None = None, request=None) -> dict:
        template = email_templates.TEMPLATES[key]
        subject, body = email_templates.render_text(template, payload["subject"], payload["body"], template.sample)
        return {
            "subject": subject,
            "body": body,
            "sample_context": dict(template.sample),
            "placeholders": dict(template.placeholders),
            "required_placeholders": list(template.required),
        }


def _purposes() -> dict[str, str]:
    from momcare_platform.core.patients import consents  # noqa: PLC0415

    return dict(consents.PURPOSE_LABELS)


class ConsentTextKind(ContentKind):
    code = KIND_CONSENT
    label = "Consent text"
    description = (
        "The wording she is shown for each consent purpose, in English and Urdu. New versions only: each "
        "published version gets its own version id, joins the purpose's version list (the last is current) and "
        "is never changed or withdrawn."
    )
    fields = ("version", "title_en", "title_ur", "text_en", "text_ur")
    multiple_published = True
    retirable = False

    def keys(self) -> list[dict]:
        return [{"key": code, "label": label, "has_default": False} for code, label in _purposes().items()]

    def defaults(self) -> dict[str, dict]:
        return {}  # the code's versions have no wording on the server

    def check_key(self, key: str) -> None:
        if key not in _purposes():
            raise KeyRefused("unknown_key", f"There is no consent purpose called '{key}'.")

    def code_labels(self, key: str) -> list[str]:
        return list(settings.MOMCARE_CONSENT_TEXT_VERSIONS.get(key) or [])

    def label_of(self, payload: dict) -> str:
        return str(payload.get("version") or "")

    def validate(self, payload, key: str, *, at_read: bool = False) -> dict:
        checker = Checker(payload, self.fields)
        version = checker.text("version", max_length=32, single_line=True)
        if version and not _VERSION_ID.match(version):
            checker.error("version", "Letters, digits, dot, dash and underscore only (e.g. 2026-12-10).")
        checker.text("title_en", max_length=150, single_line=True)
        checker.text("title_ur", max_length=150, single_line=True)
        checker.text("text_en", max_length=CONSENT_TEXT_MAX)
        checker.text("text_ur", max_length=CONSENT_TEXT_MAX)
        return checker.done()

    def preview(self, payload: dict, key: str, *, language: str | None = None, request=None) -> dict:
        body = {"purpose": key, "label": _purposes().get(key, key), "version": payload["version"]}
        if language:
            body.update(title=payload[f"title_{language}"], text=payload[f"text_{language}"], language=language)
        else:
            body.update({name: payload[name] for name in ("title_en", "title_ur", "text_en", "text_ur")})
        return body


class CrisisHelplineKind(ContentKind):
    code = KIND_HELPLINE
    label = "Crisis helplines"
    description = (
        "Per country (ISO code): the helplines her app shows after a self-harm answer, beside her hospital's "
        "phone. No default and no seed: a number appears only once entered with its source and the date it "
        "was confirmed, and approved."
    )
    fields = ("text_en", "text_ur", "lines", "source_name", "source_url", "verified_on")
    new_keys = True

    def keys(self) -> list[dict]:
        from momcare_platform.core.geo.models import Country  # noqa: PLC0415

        used = sorted(set(ContentVersion.objects.filter(kind=self.code).values_list("key", flat=True)))
        names = dict(Country.objects.filter(code__in=used).values_list("code", "name"))
        return [{"key": code, "label": names.get(code, code), "has_default": False} for code in used]

    def defaults(self) -> dict[str, dict]:
        return {}  # never seeded

    def check_key(self, key: str) -> None:
        from momcare_platform.core.geo.models import Country  # noqa: PLC0415

        if len(key) != 2 or not key.isupper() or not Country.objects.filter(code=key).exists():
            raise KeyRefused("unknown_key", "Use a country's ISO alpha-2 code in capitals, for example PK.")

    def validate(self, payload, key: str, *, at_read: bool = False) -> dict:
        checker = Checker(payload, self.fields)
        checker.text("text_en", max_length=1000)
        checker.text("text_ur", max_length=1000)
        checker.text("source_name", max_length=200, single_line=True)
        checker.url("source_url", required=False)
        checker.day("verified_on")
        lines = checker.payload.get("lines")
        clean_lines = []
        if not isinstance(lines, list) or not 1 <= len(lines) <= 5:
            checker.error("lines", "From 1 to 5 helplines.")
        else:
            for index, line in enumerate(lines):
                sub = Checker(line, ("name", "number", "hours", "note"))
                sub.text("name", max_length=100, single_line=True)
                number = sub.text("number", max_length=30, single_line=True)
                if number and not _PHONE.match(number):
                    sub.error("number", "Digits, spaces, brackets, dashes and a leading + only.")
                sub.text("hours", max_length=100, required=False, single_line=True)
                sub.text("note", max_length=200, required=False, single_line=True)
                if sub.errors:
                    for name, messages in sub.errors.items():
                        checker.errors.setdefault(f"lines[{index}].{name}", []).extend(messages)
                else:
                    clean_lines.append(sub.out)
        checker.out["lines"] = clean_lines
        return checker.done()

    def preview(self, payload: dict, key: str, *, language: str | None = None, request=None) -> dict:
        return helpline_payload(key, payload, language=language)


def helpline_payload(country_code: str, payload: dict, *, language: str | None = None) -> dict:
    """How her app is given a country's helplines."""
    body = {
        "country_code": country_code,
        "lines": payload["lines"],
        "source_name": payload["source_name"],
        "source_url": payload.get("source_url") or "",
        "verified_on": payload["verified_on"],
    }
    if language:
        body["text"] = payload[f"text_{language}"]
    else:
        body["text_en"], body["text_ur"] = payload["text_en"], payload["text_ur"]
    return body


def register_all() -> None:
    register(EmailTemplateKind())
    register(ConsentTextKind())
    register(CrisisHelplineKind())
