"""Reading and writing content versions (Phase 20, design A4/X10).

**Reading** (every consumer): ``resolve`` / ``resolve_all`` return the
effective payload of a key -- the published version when there is one that
still validates, else the code default. A published version that fails its
kind's checks at read time (edited by hand in the database, or made stale by a
code change) is skipped with a log line naming the version id only, never its
text. One indexed query per kind per call; no cache, so a publish is visible
at once on every web and worker process.

**Writing** (the console only): ``create_version`` -> ``submit`` ->
``approve`` -> ``publish`` (-> ``retire``), or ``reject``. Each step validates
again, approval and publication run the kind's render test, and every step
writes one ``PlatformAuditLog`` row (target ``content``). With
``MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED`` the approver must be another
platform admin than the version's author and submitter.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from momcare_platform.core.content import registry
from momcare_platform.core.content.models import ContentVersion
from momcare_platform.core.content.registry import ContentInvalid, ContentKind, KeyRefused

logger = logging.getLogger(__name__)

__all__ = [
    "ContentInvalid",
    "ContentRefused",
    "KeyRefused",
    "approve",
    "create_version",
    "publish",
    "published_payload",
    "reject",
    "resolve",
    "resolve_all",
    "retire",
    "submit",
    "update_draft",
]


class ContentRefused(Exception):
    """A workflow step that cannot happen now (409 unless ``status`` says)."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ── Reading ──────────────────────────────────────────────────────────────────


def kind_or_none(code: str) -> ContentKind | None:
    return registry.get(code)


def published_payload(kind: str, key: str) -> tuple[str, dict] | None:
    """``(version_id, payload)`` of the published version of one key, or
    None. Raw: callers re-check it (emails through their template check)."""
    row = (
        ContentVersion.objects.filter(kind=kind, key=key, status=ContentVersion.STATUS_PUBLISHED)
        .order_by("-published_at")
        .values_list("id", "payload")
        .first()
    )
    return (str(row[0]), row[1]) if row else None


def _checked(kind: ContentKind, version_id, key: str, payload) -> dict | None:
    try:
        return kind.validate(payload, key, at_read=True)
    except Exception:  # noqa: BLE001 - a broken override must never break a read
        logger.warning(
            "Published content version %s (%s/%s) failed its checks at read time; the code default was used",
            version_id,
            kind.code,
            key,
        )
        return None


def resolve(kind_code: str, key: str) -> dict | None:
    """The effective payload of ``key``: its published version if that still
    validates, else the code default (None when neither exists)."""
    kind = registry.get(kind_code)
    if kind is None:
        return None
    published = published_payload(kind_code, key)
    if published is not None:
        checked = _checked(kind, published[0], key, published[1])
        if checked is not None:
            return checked
    return kind.default(key)


def resolve_all(kind_code: str) -> dict[str, dict]:
    """Every key's effective payload: the defaults the kind lists, with each
    published (and still valid) version laid over its key, plus published keys
    that have no default (a new tip). One query for the overrides."""
    kind = registry.get(kind_code)
    if kind is None:
        return {}
    result: dict[str, dict] = dict(kind.defaults())
    for version_id, key, payload in (
        ContentVersion.objects.filter(kind=kind_code, status=ContentVersion.STATUS_PUBLISHED)
        .order_by("published_at")
        .values_list("id", "key", "payload")
    ):
        checked = _checked(kind, version_id, key, payload)
        if checked is not None:
            result[key] = checked
    return result


def effective_with_source(kind: ContentKind, key: str) -> tuple[dict | None, str, ContentVersion | None]:
    """For the console: the effective payload, where it comes from
    (``published`` / ``default`` / ``none``) and the published version."""
    version = (
        ContentVersion.objects.filter(kind=kind.code, key=key, status=ContentVersion.STATUS_PUBLISHED)
        .order_by("-published_at")
        .first()
    )
    if version is not None:
        checked = _checked(kind, version.pk, key, version.payload)
        if checked is not None:
            return checked, "published", version
    default = kind.default(key)
    return default, ("default" if default is not None else "none"), version


# ── Writing (the console) ────────────────────────────────────────────────────


def _audit(version: ContentVersion, verb: str, *, by, request=None, note: str = "", metadata: dict | None = None):
    from momcare_platform.core.platform_admin import audit  # noqa: PLC0415
    from momcare_platform.core.platform_admin.models import PlatformAuditLog  # noqa: PLC0415

    audit.record(
        actor=by,
        action=f"content.{verb}",
        target_type=PlatformAuditLog.TARGET_CONTENT,
        target_id=version.pk,
        target_label=f"{version.kind}/{version.key} v{version.number}",
        note=note,
        metadata={"status": version.status, **(metadata or {})},
        request=request,
    )


def _edited_by(version: ContentVersion, user) -> bool:
    """Whether ``user`` changed this version's draft. Review batch 43: a second
    admin could edit another's draft (any wording) and then approve it, so the
    second-approver rule never saw two people. The audit row is the record of
    every edit, so it is read here rather than a second list of editors."""
    from momcare_platform.core.platform_admin.models import PlatformAuditLog  # noqa: PLC0415

    return PlatformAuditLog.objects.filter(
        target_type=PlatformAuditLog.TARGET_CONTENT,
        target_id=str(version.pk),
        action="content.update",
        actor_id=user.pk,
    ).exists()


def _kind(code: str) -> ContentKind:
    kind = registry.get(code)
    if kind is None:
        raise ContentRefused("unknown_type", f"There is no content type '{code}'.", status=404)
    return kind


def _complete(kind: ContentKind, key: str, payload: dict, base: dict | None) -> dict:
    """Fields left out of ``payload`` are copied from ``base`` (the current
    effective content), so a stored version is always complete."""
    if not isinstance(payload, dict):
        raise ContentInvalid({"payload": ["Send an object of the content's fields."]})
    merged = {name: value for name, value in (base or {}).items() if name in kind.fields}
    merged.update(payload)
    return merged


def _validate(kind: ContentKind, key: str, payload: dict, *, exclude_id=None) -> dict:
    clean = kind.validate(payload, key)
    label = kind.label_of(clean)
    if label:
        clash = ContentVersion.objects.filter(
            kind=kind.code,
            key=key,
            label=label,
            status__in=[
                ContentVersion.STATUS_SUBMITTED,
                ContentVersion.STATUS_APPROVED,
                ContentVersion.STATUS_PUBLISHED,
                ContentVersion.STATUS_RETIRED,
            ],
        ).exclude(pk=exclude_id)
        if clash.exists() or label in kind_code_labels(kind, key):
            raise ContentInvalid({"version": [f"Version '{label}' already exists for {key}; choose a new one."]})
    return clean


def kind_code_labels(kind: ContentKind, key: str) -> list[str]:
    """Version ids the code already uses for this key (consent texts)."""
    getter = getattr(kind, "code_labels", None)
    return list(getter(key)) if getter else []


@transaction.atomic
def create_version(kind_code: str, key: str, payload: dict, *, by, note: str = "", request=None) -> ContentVersion:
    kind = _kind(kind_code)
    kind.check_key(key)
    # Serialise version numbers per key: lock the key's rows (FOR UPDATE
    # cannot take an aggregate). Two first versions racing hit the unique
    # constraint instead, which answers 409.
    numbers = list(
        ContentVersion.objects.select_for_update().filter(kind=kind_code, key=key).values_list("number", flat=True)
    )
    last = max(numbers, default=0)
    base, _source, _published = effective_with_source(kind, key)
    clean = _validate(kind, key, _complete(kind, key, payload, base))
    version = ContentVersion.objects.create(
        kind=kind_code,
        key=key,
        number=(last or 0) + 1,
        payload=clean,
        label=kind.label_of(clean),
        note=(note or "")[:500],
        created_by=by,
    )
    _audit(version, "create", by=by, request=request, note=note)
    return version


def _locked(version: ContentVersion) -> ContentVersion:
    return ContentVersion.objects.select_for_update().get(pk=version.pk)


@transaction.atomic
def update_draft(version: ContentVersion, payload: dict, *, by, note: str | None = None, request=None):
    version = _locked(version)
    if version.status != ContentVersion.STATUS_DRAFT:
        raise ContentRefused("not_draft", "Only a draft can be edited; a submitted version never changes.")
    kind = _kind(version.kind)
    clean = _validate(kind, version.key, _complete(kind, version.key, payload, version.payload), exclude_id=version.pk)
    version.payload = clean
    version.label = kind.label_of(clean)
    if note is not None:
        version.note = note[:500]
    version.save(update_fields=["payload", "label", "note", "updated_at"])
    _audit(version, "update", by=by, request=request)
    return version


@transaction.atomic
def submit(version: ContentVersion, *, by, request=None) -> ContentVersion:
    version = _locked(version)
    if version.status != ContentVersion.STATUS_DRAFT:
        raise ContentRefused("not_draft", "Only a draft can be submitted for approval.")
    kind = _kind(version.kind)
    _validate(kind, version.key, version.payload, exclude_id=version.pk)
    version.status = ContentVersion.STATUS_SUBMITTED
    version.submitted_by = by
    version.submitted_at = timezone.now()
    version.save(update_fields=["status", "submitted_by", "submitted_at", "updated_at"])
    _audit(version, "submit", by=by, request=request)
    return version


def _render_test(kind: ContentKind, version: ContentVersion) -> None:
    try:
        kind.render_test(version.payload, version.key)
    except ContentInvalid:
        raise
    except Exception as exc:  # noqa: BLE001 - any failure is a refusal, never a 500
        raise ContentInvalid({"payload": [f"This version cannot be rendered: {type(exc).__name__}."]}) from exc


@transaction.atomic
def approve(version: ContentVersion, *, by, request=None) -> ContentVersion:
    version = _locked(version)
    if version.status != ContentVersion.STATUS_SUBMITTED:
        raise ContentRefused("not_submitted", "Only a submitted version can be approved.")
    if getattr(settings, "MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED", False) and (
        by.pk in (version.created_by_id, version.submitted_by_id) or _edited_by(version, by)
    ):
        raise ContentRefused(
            "second_approver_required",
            "Another platform administrator must approve this version (the author and the submitter cannot).",
            status=403,
        )
    kind = _kind(version.kind)
    _render_test(kind, version)
    version.status = ContentVersion.STATUS_APPROVED
    version.approved_by = by
    version.approved_at = timezone.now()
    version.save(update_fields=["status", "approved_by", "approved_at", "updated_at"])
    _audit(version, "approve", by=by, request=request)
    return version


@transaction.atomic
def reject(version: ContentVersion, *, by, reason: str, request=None) -> ContentVersion:
    version = _locked(version)
    if version.status not in (ContentVersion.STATUS_DRAFT, ContentVersion.STATUS_SUBMITTED):
        raise ContentRefused("not_rejectable", "Only a draft or a submitted version can be rejected.")
    reason = (reason or "").strip()
    if not reason:
        raise ContentInvalid({"reason": ["Say why it is rejected."]})
    version.status = ContentVersion.STATUS_REJECTED
    version.rejected_by = by
    version.rejected_at = timezone.now()
    version.rejection_reason = reason[:1000]
    version.save(update_fields=["status", "rejected_by", "rejected_at", "rejection_reason", "updated_at"])
    _audit(version, "reject", by=by, request=request, note=reason)
    return version


@transaction.atomic
def publish(version: ContentVersion, *, by, request=None) -> ContentVersion:
    """Make ``version`` the live override (an approved version, or a retired
    one again -- the rollback). The key's previously published version is
    retired in the same transaction (not for consent texts: every published
    wording stays)."""
    version = _locked(version)
    republish = version.status == ContentVersion.STATUS_RETIRED and version.approved_at is not None
    if version.status != ContentVersion.STATUS_APPROVED and not republish:
        raise ContentRefused("not_approved", "Only an approved (or a retired) version can be published.")
    kind = _kind(version.kind)
    _render_test(kind, version)
    now = timezone.now()
    if not kind.multiple_published:
        for previous in ContentVersion.objects.select_for_update().filter(
            kind=version.kind, key=version.key, status=ContentVersion.STATUS_PUBLISHED
        ):
            previous.status = ContentVersion.STATUS_RETIRED
            previous.retired_by = by
            previous.retired_at = now
            previous.save(update_fields=["status", "retired_by", "retired_at", "updated_at"])
            _audit(previous, "retire", by=by, request=request, metadata={"superseded_by": str(version.pk)})
    version.status = ContentVersion.STATUS_PUBLISHED
    version.published_by = by
    version.published_at = now
    version.save(update_fields=["status", "published_by", "published_at", "updated_at"])
    _audit(version, "publish", by=by, request=request, metadata={"republished": republish})
    return version


@transaction.atomic
def retire(version: ContentVersion, *, by, request=None) -> ContentVersion:
    """Stop using a published version: its key falls back to the code
    default (or, for a key with no default, disappears)."""
    version = _locked(version)
    kind = _kind(version.kind)
    if not kind.retirable:
        raise ContentRefused(
            "not_retirable",
            "A published consent text is never withdrawn: women agreed to those exact words. Publish a new version.",
        )
    if version.status != ContentVersion.STATUS_PUBLISHED:
        raise ContentRefused("not_published", "Only a published version can be retired.")
    version.status = ContentVersion.STATUS_RETIRED
    version.retired_by = by
    version.retired_at = timezone.now()
    version.save(update_fields=["status", "retired_by", "retired_at", "updated_at"])
    _audit(version, "retire", by=by, request=request)
    return version
