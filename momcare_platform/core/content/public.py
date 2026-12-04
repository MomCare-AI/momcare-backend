"""What the rest of the platform reads from the content layer: consent text
versions and their wording, and a country's crisis helplines (Phase 20)."""

from __future__ import annotations

from collections import defaultdict

from django.conf import settings

from momcare_platform.core.content import services
from momcare_platform.core.content.core_kinds import helpline_payload
from momcare_platform.core.content.models import KIND_CONSENT, KIND_HELPLINE, ContentVersion


def published_consent_versions() -> dict[str, list[ContentVersion]]:
    """purpose -> its published consent texts, oldest first. One query."""
    by_purpose: dict[str, list[ContentVersion]] = defaultdict(list)
    for version in ContentVersion.objects.filter(kind=KIND_CONSENT, status=ContentVersion.STATUS_PUBLISHED).order_by(
        "published_at", "number"
    ):
        by_purpose[version.key].append(version)
    return by_purpose


def consent_version_ids() -> dict[str, list[str]]:
    """purpose -> every version id she may be shown: the code's list, then the
    published server-side versions in publication order. The last is current."""
    published = published_consent_versions()
    result: dict[str, list[str]] = {}
    for purpose, ids in settings.MOMCARE_CONSENT_TEXT_VERSIONS.items():
        result[purpose] = list(ids)
    for purpose, versions in published.items():
        known = result.setdefault(purpose, [])
        known.extend(v.label for v in versions if v.label not in known)
    return result


def consent_texts(purposes, labels: dict[str, str], *, language: str | None = None) -> list[dict]:
    """The version list of each purpose with the wording the server holds.
    A version from the code's list has no wording here (``source: app``: the
    app ships it); a published one carries its title and text."""
    published = published_consent_versions()
    ids = consent_version_ids()
    rows = []
    for purpose in purposes:
        versions = ids.get(purpose, [])
        by_label = {v.label: v for v in published.get(purpose, [])}
        current = versions[-1] if versions else ""
        entries = []
        for version_id in versions:
            stored = by_label.get(version_id)
            entry: dict = {
                "version": version_id,
                "current": version_id == current,
                "source": "server" if stored is not None else "app",
                "published_at": stored.published_at if stored is not None else None,
            }
            if stored is None:
                entry["note"] = "This wording is held in the MomCare apps, not on the server."
            if language:
                entry["title"] = stored.payload.get(f"title_{language}") if stored is not None else None
                entry["text"] = stored.payload.get(f"text_{language}") if stored is not None else None
            else:
                for name in ("title_en", "title_ur", "text_en", "text_ur"):
                    entry[name] = stored.payload.get(name) if stored is not None else None
            entries.append(entry)
        rows.append(
            {
                "purpose": purpose,
                "label": labels.get(purpose, purpose),
                "current_version": current,
                "versions": entries,
            }
        )
    return rows


def helplines_for(country_code: str | None, *, language: str | None = None) -> dict | None:
    """A country's approved crisis helplines, or None (none entered yet)."""
    if not country_code:
        return None
    payload = services.resolve(KIND_HELPLINE, country_code.upper())
    return helpline_payload(country_code.upper(), payload, language=language) if payload else None
