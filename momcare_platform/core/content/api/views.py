"""The content console (Phase 20, design A4): platform admins draft, submit,
approve, publish and retire versions of platform content.

- ``GET /api/platform-admin/content/`` -- the kinds (``?type=`` lists one
  kind's keys with their published version and pending work);
- ``GET /api/platform-admin/content/{type}/{key}/`` -- one key: its code
  default, what is served now and where it comes from;
- ``GET|POST …/{type}/{key}/versions/``; ``GET|PATCH …/versions/{id}/`` (a
  draft only);
- ``POST …/versions/{id}/submit|approve|reject|publish|retire|preview/``;
- ``POST …/{type}/{key}/audio/`` -- the Urdu recording of a week's content
  (multipart; MP3/M4A/OGG checked on the bytes), as a new draft.

Platform admin only (``PlatformConsoleView``: ``IsPlatformAdmin``, the whole
dispatch in ``bypass_rls()``); every write is audited (``PlatformAuditLog``,
target ``content``). Content is platform data, never clinical data.
"""

from __future__ import annotations

from collections import Counter, defaultdict

from django.db.models import Count, ForeignObjectRel
from rest_framework import status
from rest_framework.response import Response

from momcare_platform.core.content import registry, services
from momcare_platform.core.content.models import ContentVersion
from momcare_platform.core.content.registry import ContentInvalid, KeyRefused
from momcare_platform.core.platform_admin.api.console_views import PlatformConsoleView

TYPE_NOT_FOUND = {"detail": "No such content type.", "code": "unknown_type"}
VERSION_NOT_FOUND = {"detail": "Content version not found."}
_PEOPLE = ("created_by", "submitted_by", "approved_by", "rejected_by", "published_by", "retired_by")
LANGUAGES = ("en", "ur")


def _person(user) -> dict | None:
    if user is None:
        return None
    return {"id": str(user.pk), "email": user.email, "name": user.get_full_name() or user.email}


def version_payload(version: ContentVersion) -> dict:
    body = {
        "id": str(version.pk),
        "type": version.kind,
        "key": version.key,
        "number": version.number,
        "status": version.status,
        "status_display": version.get_status_display(),
        "payload": version.payload,
        "note": version.note,
        "rejection_reason": version.rejection_reason,
        "created_at": version.created_at,
        "updated_at": version.updated_at,
    }
    for name in _PEOPLE:
        body[name] = _person(getattr(version, name))
    for name in ("submitted_at", "approved_at", "rejected_at", "published_at", "retired_at"):
        body[name] = getattr(version, name)
    return body


def _refusal(exc) -> Response:
    if isinstance(exc, ContentInvalid):
        return Response(exc.errors, status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, KeyRefused):
        return Response({"detail": exc.message, "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"detail": exc.message, "code": exc.code}, status=exc.status)


def _versions():
    return ContentVersion.objects.select_related(*_PEOPLE)


class ContentTypeListView(PlatformConsoleView):
    def get(self, request):
        """The content kinds; with ``?type=`` that kind's keys."""
        code = (request.query_params.get("type") or "").strip()
        if code:
            kind = registry.get(code)
            if kind is None:
                return Response(TYPE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
            return Response(self.keys_of(kind))
        counts: dict[str, Counter] = defaultdict(Counter)
        for kind_code, state, n in (
            ContentVersion.objects.values("kind", "status").annotate(n=Count("id")).values_list("kind", "status", "n")
        ):
            counts[kind_code][state] = n
        rows = [
            {
                "type": kind.code,
                "label": kind.label,
                "description": kind.description,
                "fields": list(kind.fields),
                "locked_fields": list(kind.locked_fields),
                "languages": list(kind.languages),
                "new_keys": kind.new_keys,
                "multiple_published": kind.multiple_published,
                "retirable": kind.retirable,
                "has_audio": kind.audio_field is not None,
                "versions": {state: counts[kind.code].get(state, 0) for state, _ in ContentVersion.STATUS_CHOICES},
            }
            for kind in registry.REGISTRY.values()
        ]
        return Response({"count": len(rows), "results": rows})

    @staticmethod
    def keys_of(kind) -> dict:
        rows = {row["key"]: dict(row) for row in kind.keys()}
        per_key: dict[str, dict] = defaultdict(lambda: {"drafts": 0, "awaiting_approval": 0, "approved": 0})
        published: dict[str, dict] = {}
        for key, state, pk, number, published_at in ContentVersion.objects.filter(kind=kind.code).values_list(
            "key", "status", "id", "number", "published_at"
        ):
            rows.setdefault(key, {"key": key, "label": key, "has_default": False})
            if state == ContentVersion.STATUS_DRAFT:
                per_key[key]["drafts"] += 1
            elif state == ContentVersion.STATUS_SUBMITTED:
                per_key[key]["awaiting_approval"] += 1
            elif state == ContentVersion.STATUS_APPROVED:
                per_key[key]["approved"] += 1
            elif state == ContentVersion.STATUS_PUBLISHED:
                current = published.get(key)
                if current is None or (published_at and published_at > current["published_at"]):
                    published[key] = {"id": str(pk), "number": number, "published_at": published_at}
        results = []
        for key in sorted(rows):
            results.append({**rows[key], "published_version": published.get(key), **per_key[key]})
        return {"type": kind.code, "label": kind.label, "count": len(results), "results": results}


class _KindView(PlatformConsoleView):
    def kind_or_404(self, code):
        kind = registry.get(code)
        return kind


class ContentKeyDetailView(_KindView):
    def get(self, request, type_code, key):
        """One key: its code default, what is served now and from where."""
        kind = self.kind_or_404(type_code)
        if kind is None:
            return Response(TYPE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            kind.check_key(key)
        except KeyRefused as exc:
            if exc.code == "locked" or not ContentVersion.objects.filter(kind=kind.code, key=key).exists():
                return Response({"detail": exc.message, "code": exc.code}, status=status.HTTP_404_NOT_FOUND)
        effective, source, published = services.effective_with_source(kind, key)
        counts = dict(
            ContentVersion.objects.filter(kind=kind.code, key=key)
            .values("status")
            .annotate(n=Count("id"))
            .values_list("status", "n")
        )
        return Response(
            {
                "type": kind.code,
                "key": key,
                "default": kind.default(key),
                "effective": effective,
                "effective_source": source,
                "published_version": (
                    {"id": str(published.pk), "number": published.number, "published_at": published.published_at}
                    if published is not None
                    else None
                ),
                "versions": {state: counts.get(state, 0) for state, _ in ContentVersion.STATUS_CHOICES},
                "fields": list(kind.fields),
                "locked_fields": list(kind.locked_fields),
            }
        )


class ContentVersionListView(_KindView):
    def get(self, request, type_code, key):
        """Every version of this key, newest first."""
        kind = self.kind_or_404(type_code)
        if kind is None:
            return Response(TYPE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        queryset = _versions().filter(kind=kind.code, key=key)
        state = (request.query_params.get("status") or "").strip()
        if state:
            queryset = queryset.filter(status__in=[s for s in state.split(",") if s])
        from momcare_platform.core.common.pagination import DefaultPagination  # noqa: PLC0415

        paginator = DefaultPagination()
        page = paginator.paginate_queryset(queryset.order_by("-number"), request, view=self)
        return paginator.get_paginated_response([version_payload(v) for v in page])

    def post(self, request, type_code, key):
        """A new draft. ``payload``: the fields to change (the rest are copied
        from what is served now); ``note``: why."""
        kind = self.kind_or_404(type_code)
        if kind is None:
            return Response(TYPE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        unknown = sorted(set(request.data) - {"payload", "note"})
        if unknown:
            return Response({name: ["Unknown field."] for name in unknown}, status=status.HTTP_400_BAD_REQUEST)
        note = request.data.get("note") or ""
        if not isinstance(note, str) or len(note) > 500:
            return Response({"note": ["Text of at most 500 characters."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            version = services.create_version(
                kind.code, key, request.data.get("payload") or {}, by=request.user, note=note, request=request
            )
        except (ContentInvalid, KeyRefused, services.ContentRefused) as exc:
            return _refusal(exc)
        return Response(version_payload(_versions().get(pk=version.pk)), status=status.HTTP_201_CREATED)


class _VersionView(_KindView):
    def version_or_none(self, type_code, key, version_id) -> ContentVersion | None:
        return _versions().filter(pk=version_id, kind=type_code, key=key).first()


class ContentVersionDetailView(_VersionView):
    def get(self, request, type_code, key, version_id):
        version = self.version_or_none(type_code, key, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        return Response(version_payload(version))

    def patch(self, request, type_code, key, version_id):
        """Edit a draft (a submitted version never changes: 409 ``not_draft``)."""
        version = self.version_or_none(type_code, key, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        unknown = sorted(set(request.data) - {"payload", "note"})
        if unknown:
            return Response({name: ["Unknown field."] for name in unknown}, status=status.HTTP_400_BAD_REQUEST)
        note = request.data.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > 500):
            return Response({"note": ["Text of at most 500 characters."]}, status=status.HTTP_400_BAD_REQUEST)
        try:
            services.update_draft(
                version, request.data.get("payload") or {}, by=request.user, note=note, request=request
            )
        except (ContentInvalid, KeyRefused, services.ContentRefused) as exc:
            return _refusal(exc)
        return Response(version_payload(_versions().get(pk=version.pk)))


class _StepView(_VersionView):
    step = ""

    def post(self, request, type_code, key, version_id):
        version = self.version_or_none(type_code, key, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            self.run(request, version)
        except (ContentInvalid, KeyRefused, services.ContentRefused) as exc:
            return _refusal(exc)
        return Response(version_payload(_versions().get(pk=version.pk)))

    def run(self, request, version) -> None:  # pragma: no cover - overridden
        raise NotImplementedError


class ContentSubmitView(_StepView):
    """Submit a draft for approval (its content is fixed from now on)."""

    def run(self, request, version):
        services.submit(version, by=request.user, request=request)


class ContentApproveView(_StepView):
    """Approve a submitted version (render-tested first). With
    ``MOMCARE_CONTENT_SECOND_APPROVER_REQUIRED`` the author and the submitter
    cannot approve (403 ``second_approver_required``)."""

    def run(self, request, version):
        services.approve(version, by=request.user, request=request)


class ContentRejectView(_StepView):
    """Reject a draft or a submitted version; ``reason`` is required."""

    def run(self, request, version):
        reason = request.data.get("reason")
        services.reject(version, by=request.user, reason=reason if isinstance(reason, str) else "", request=request)


class ContentPublishView(_StepView):
    """Publish an approved version (or republish a retired one: the
    rollback); the key's previous version is retired."""

    def run(self, request, version):
        services.publish(version, by=request.user, request=request)


class ContentRetireView(_StepView):
    """Stop serving a published version: the code default is served again.
    A consent text is never retired (409 ``not_retirable``)."""

    def run(self, request, version):
        services.retire(version, by=request.user, request=request)


class ContentPreviewView(_VersionView):
    def post(self, request, type_code, key, version_id):
        """How this version would be served (``language``: en|ur, optional);
        an email is rendered with its sample context. Changes nothing."""
        version = self.version_or_none(type_code, key, version_id)
        if version is None:
            return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        language = request.data.get("language") or request.query_params.get("language") or None
        if language is not None and language not in LANGUAGES:
            return Response({"language": ["en or ur."]}, status=status.HTTP_400_BAD_REQUEST)
        kind = registry.get(version.kind)
        if kind is None:
            return Response(TYPE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            checked = kind.validate(version.payload, version.key, at_read=True)
            rendered = kind.preview(checked, version.key, language=language, request=request)
        except ContentInvalid as exc:
            return Response(exc.errors, status=status.HTTP_400_BAD_REQUEST)
        except Exception:  # noqa: BLE001 - a broken version previews as a refusal, never a 500
            return Response(
                {"detail": "This version cannot be rendered.", "code": "render_failed"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(
            {
                "id": str(version.pk),
                "type": version.kind,
                "key": version.key,
                "language": language,
                "rendered": rendered,
            }
        )


class ContentAudioUploadView(_KindView):
    def post(self, request, type_code, key):
        """Upload the Urdu recording for a key of a kind with an audio slot
        (weekly content). Multipart: ``file`` (MP3, M4A or OGG, checked on the
        bytes, at most 10 MB), optional ``version`` (a draft of this key to put
        it on; otherwise a new draft is made from what is served now) and
        ``note``. Answers the draft (201), which then goes through approval."""
        from momcare_platform.core.media import services as media_services  # noqa: PLC0415
        from momcare_platform.core.media.validation import UploadRejected  # noqa: PLC0415

        kind = self.kind_or_404(type_code)
        if kind is None or kind.audio_field is None:
            return Response(TYPE_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        try:
            kind.check_key(key)
        except KeyRefused as exc:
            return _refusal(exc)
        draft = None
        version_id = request.data.get("version")
        if version_id:
            draft = (
                _versions().filter(pk=_uuid(version_id), kind=kind.code, key=key).first()
                if _uuid(version_id)
                else None
            )
            if draft is None:
                return Response(VERSION_NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
            if draft.status != ContentVersion.STATUS_DRAFT:
                return Response(
                    {"detail": "Only a draft can take a recording.", "code": "not_draft"},
                    status=status.HTTP_409_CONFLICT,
                )
        if draft is None and services.effective_with_source(kind, key)[0] is None:
            # A recording belongs to a week's text: refused before anything is
            # stored, so no orphan file is left behind.
            return Response(
                {"detail": "Write this week's text first; a recording belongs to it.", "code": "no_content"},
                status=status.HTTP_409_CONFLICT,
            )
        # Read before anything is stored: a note sent as a file part answered
        # 500 after the recording was already saved.
        note = request.data.get("note") or "Urdu recording uploaded."
        if not isinstance(note, str):
            return Response({"note": ["Send the note as text."]}, status=status.HTTP_400_BAD_REQUEST)
        replaced = _uuid((draft.payload or {}).get(kind.audio_field)) if draft is not None else None
        try:
            asset = media_services.store_content_audio(request.FILES.get("file"), uploaded_by=request.user)
        except UploadRejected as exc:
            return Response({"file": [str(exc)], "code": exc.code}, status=status.HTTP_400_BAD_REQUEST)
        try:
            if draft is not None:
                version = services.update_draft(
                    draft, {kind.audio_field: str(asset.pk)}, by=request.user, note=note[:500], request=request
                )
            else:
                version = services.create_version(
                    kind.code,
                    key,
                    {kind.audio_field: str(asset.pk)},
                    by=request.user,
                    note=note[:500],
                    request=request,
                )
        except (ContentInvalid, KeyRefused, services.ContentRefused) as exc:
            # The recording was stored first and never expires: refused now
            # (the draft was submitted meanwhile...), its bytes go at once
            # rather than staying forever with nothing pointing at them.
            media_services.soft_delete(asset, by=request.user, remove_now=True)
            return _refusal(exc)
        if replaced is not None:
            _drop_replaced_recording(replaced, kind=kind, keep_version=version, by=request.user)
        return Response(version_payload(_versions().get(pk=version.pk)), status=status.HTTP_201_CREATED)


def _drop_replaced_recording(asset_id, *, kind, keep_version, by) -> None:
    """The draft's previous recording, once a new one replaced it: it never
    expires, so left alone it stayed stored forever with nothing pointing at
    it. Kept while any other version (a published week the draft was copied
    from, an earlier submission) still names it."""
    from momcare_platform.core.media import services as media_services  # noqa: PLC0415
    from momcare_platform.core.media.models import MediaAsset  # noqa: PLC0415

    still_named = (
        ContentVersion.objects.filter(kind=kind.code, **{f"payload__{kind.audio_field}": str(asset_id)})
        .exclude(pk=keep_version.pk)
        .exists()
    )
    if still_named:
        return
    # Any row still pointing at the file (a seeded week's recording through
    # its foreign key) keeps it too: every reverse relation, hidden ones included.
    for rel in MediaAsset._meta.get_fields(include_hidden=True):
        if not isinstance(rel, ForeignObjectRel) or rel.many_to_many or rel.related_model is None:
            continue
        if rel.related_model._base_manager.filter(**{rel.field.name: asset_id}).exists():
            return
    old = MediaAsset.objects.filter(pk=asset_id, is_deleted=False).first()
    if old is not None:
        media_services.soft_delete(old, by=by, remove_now=True)


def _uuid(value):
    import uuid  # noqa: PLC0415

    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None
