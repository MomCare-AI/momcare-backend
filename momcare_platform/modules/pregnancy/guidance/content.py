"""Tips and weekly content as overridable content (Phase 20, design A4/P5).

Registered with the content layer (``core/content``) from this app's
``ready()``: core never imports modules, so it only knows these kinds through
its registry.

- ``tip``: a key is a ``PregnancyTip`` id (the code default: the seeded table)
  or, for a tip that exists only as content, a new slug (``iron-rich-foods``).
  Overridable: weeks, title and body in English and Urdu, source, order, and
  ``active`` (a published version with ``active: false`` hides a tip).
- ``weekly_content``: keys ``pregnancy-4`` .. ``pregnancy-42`` and
  ``postnatal-1`` .. ``postnatal-6`` (the default: the seeded
  ``WeeklyContent`` row, where one exists). Overridable: title and body in both
  languages, source, and ``audio_ur`` -- the id of an Urdu recording uploaded
  through the console (``MediaAsset`` category ``content_audio``).
"""

from __future__ import annotations

import re
import uuid

from momcare_platform.core.content.models import KIND_TIP, KIND_WEEKLY
from momcare_platform.core.content.registry import Checker, ContentKind, KeyRefused, register
from momcare_platform.modules.pregnancy.guidance.models import PregnancyTip, WeeklyContent

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{2,59}$")
# Stable ids for tips that exist only as content (no table row).
_TIP_NAMESPACE = uuid.UUID("6f1b3c1e-7a54-4b8c-9f3e-2d0c5b9a7e21")
TIP_FIELDS = (
    "week_from",
    "week_to",
    "title_en",
    "title_ur",
    "body_en",
    "body_ur",
    "source_name",
    "source_url",
    "order",
    "active",
)
WEEKLY_FIELDS = ("title_en", "title_ur", "body_en", "body_ur", "source_name", "source_url", "audio_ur")


def _as_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None


def tip_payload(tip: PregnancyTip) -> dict:
    return {
        "week_from": tip.week_from,
        "week_to": tip.week_to,
        "title_en": tip.title_en,
        "title_ur": tip.title_ur,
        "body_en": tip.body_en,
        "body_ur": tip.body_ur,
        "source_name": tip.source_name,
        "source_url": tip.source_url,
        "order": tip.order,
        "active": tip.is_active,
    }


def tip_id(key: str) -> str:
    """The id a tip is served with: its row's id, or a stable id from its slug."""
    return key if _as_uuid(key) else str(uuid.uuid5(_TIP_NAMESPACE, f"tip:{key}"))


class TipKind(ContentKind):
    code = KIND_TIP
    label = "Pregnancy tip"
    description = (
        "Short sourced tips for a range of weeks (her app's my-tips), in English and Urdu. A key is an existing "
        "tip's id, or a new slug for a tip that exists only as content; 'active: false' hides a tip."
    )
    fields = TIP_FIELDS
    new_keys = True

    def keys(self) -> list[dict]:
        return [
            {
                "key": str(tip.pk),
                "label": f"Weeks {tip.week_from}-{tip.week_to}: {tip.title_en}",
                "has_default": True,
                "active": tip.is_active,
            }
            for tip in PregnancyTip.objects.order_by("week_from", "order")
        ]

    def check_key(self, key: str) -> None:
        pk = _as_uuid(key)
        if pk is not None:
            # One spelling per tip (review batch 53): an upper-case or dashless
            # id is the same tip under another key, so two overrides of it
            # were published at once and her app showed the tip twice.
            if key != str(pk):
                raise KeyRefused("invalid_key", f"Write the tip's id as {pk}.")
            if not PregnancyTip.objects.filter(pk=pk).exists():
                raise KeyRefused("unknown_key", "There is no tip with this id; use a slug for a new tip.")
            return
        if not _SLUG.match(key):
            raise KeyRefused("invalid_key", "A new tip's key is a slug: lower-case letters, digits and dashes.")

    def default(self, key: str) -> dict | None:
        pk = _as_uuid(key)
        tip = PregnancyTip.objects.filter(pk=pk).first() if pk else None
        return tip_payload(tip) if tip else None

    def defaults(self) -> dict[str, dict]:
        return {str(tip.pk): tip_payload(tip) for tip in PregnancyTip.objects.all()}

    def validate(self, payload, key: str, *, at_read: bool = False) -> dict:
        checker = Checker(payload, self.fields)
        week_from = checker.integer("week_from", low=1, high=42)
        week_to = checker.integer("week_to", low=1, high=42)
        if week_from is not None and week_to is not None and week_to < week_from:
            checker.error("week_to", "Must not be before week_from.")
        checker.text("title_en", max_length=120, single_line=True)
        checker.text("title_ur", max_length=120, single_line=True)
        checker.text("body_en", max_length=1000)
        checker.text("body_ur", max_length=1000)
        checker.text("source_name", max_length=200, single_line=True)
        checker.url("source_url")
        checker.integer("order", low=0, high=1000, default=0)
        checker.boolean("active", default=True)
        return checker.done()

    def preview(self, payload: dict, key: str, *, language: str | None = None, request=None) -> dict:
        return served_tip(key, payload)


def served_tip(key: str, payload: dict) -> dict:
    """One tip as her app receives it (the Phase 8 shape, plus ``key``)."""
    return {
        "id": tip_id(key),
        "key": key,
        "week_from": payload["week_from"],
        "week_to": payload["week_to"],
        "title_en": payload["title_en"],
        "title_ur": payload["title_ur"],
        "body_en": payload["body_en"],
        "body_ur": payload["body_ur"],
        "source_name": payload["source_name"],
        "source_url": payload["source_url"],
    }


def weekly_keys() -> list[str]:
    return [f"{stage}-{week}" for stage, (low, high) in WeeklyContent.WEEKS.items() for week in range(low, high + 1)]


def weekly_payload(row: WeeklyContent) -> dict:
    return {
        "title_en": row.title_en,
        "title_ur": row.title_ur,
        "body_en": row.body_en,
        "body_ur": row.body_ur,
        "source_name": row.source_name,
        "source_url": row.source_url,
        "audio_ur": str(row.audio_ur_id) if row.audio_ur_id else None,
    }


def parse_weekly_key(key: str) -> tuple[str, int] | None:
    stage, _, week = key.partition("-")
    # "pregnancy-012" is refused (review batch 53): a second key for week 12,
    # published beside "pregnancy-12" but never served.
    if stage not in WeeklyContent.WEEKS or not week.isdigit() or week != str(int(week)):
        return None
    low, high = WeeklyContent.WEEKS[stage]
    return (stage, int(week)) if low <= int(week) <= high else None


class WeeklyContentKind(ContentKind):
    code = KIND_WEEKLY
    label = "Weekly pregnancy content"
    description = (
        "Her week's content (pregnancy weeks 4-42, postnatal weeks 1-6) in English and Urdu with its source, "
        "and an optional Urdu recording (uploaded through the audio endpoint; MP3/M4A/OGG)."
    )
    fields = WEEKLY_FIELDS
    audio_field = "audio_ur"

    def keys(self) -> list[dict]:
        rows = {row.key: row for row in WeeklyContent.objects.all()}
        result = []
        for key in weekly_keys():
            row = rows.get(key)
            result.append(
                {
                    "key": key,
                    "label": row.title_en if row else "(no content yet)",
                    "has_default": row is not None and row.is_active,
                }
            )
        return result

    def check_key(self, key: str) -> None:
        if parse_weekly_key(key) is None:
            raise KeyRefused("unknown_key", "Keys are pregnancy-4 .. pregnancy-42 or postnatal-1 .. postnatal-6.")

    def default(self, key: str) -> dict | None:
        parsed = parse_weekly_key(key)
        if parsed is None:
            return None
        row = WeeklyContent.objects.filter(stage=parsed[0], week=parsed[1], is_active=True).first()
        return weekly_payload(row) if row else None

    def defaults(self) -> dict[str, dict]:
        return {row.key: weekly_payload(row) for row in WeeklyContent.objects.filter(is_active=True)}

    def validate(self, payload, key: str, *, at_read: bool = False) -> dict:
        checker = Checker(payload, self.fields)
        checker.text("title_en", max_length=120, single_line=True)
        checker.text("title_ur", max_length=120, single_line=True)
        checker.text("body_en", max_length=2000)
        checker.text("body_ur", max_length=2000)
        checker.text("source_name", max_length=200, single_line=True)
        checker.url("source_url")
        audio = checker.payload.get("audio_ur")
        if audio in (None, ""):
            checker.out["audio_ur"] = None
        elif _as_uuid(audio) is None:
            checker.error("audio_ur", "The id of an uploaded recording, or null.")
        else:
            if not at_read and audio_asset(audio) is None:
                checker.error("audio_ur", "No uploaded recording has this id.")
            checker.out["audio_ur"] = str(_as_uuid(audio))
        return checker.done()

    def preview(self, payload: dict, key: str, *, language: str | None = None, request=None) -> dict:
        return served_week(key, payload, request=request)


def audio_asset(asset_id):
    """The recording, if it exists and still has its file. Read under the
    bypass with an explicit category filter: platform content has no hospital,
    so no tenant session sees the row (and the filter is the scope)."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.media.models import MediaAsset  # noqa: PLC0415

    pk = _as_uuid(asset_id)
    if pk is None:
        return None
    with bypass_rls():
        asset = MediaAsset.objects.filter(
            pk=pk, category=MediaAsset.CATEGORY_CONTENT_AUDIO, organization__isnull=True, is_deleted=False
        ).first()
    return asset if asset is not None and asset.has_file else None


def served_week(key: str, payload: dict, *, request=None) -> dict:
    """One week's entry as her app receives it. The recording leaves only as a
    5-minute signed link (minted here, for the signed-in caller)."""
    from momcare_platform.core.media.links import mint_link  # noqa: PLC0415

    stage, week = parse_weekly_key(key) or ("", 0)
    audio = None
    asset = audio_asset(payload.get("audio_ur")) if payload.get("audio_ur") else None
    if asset is not None:
        audio = {"mime_type": asset.mime_type, "size_bytes": asset.size_bytes}
        if request is not None:
            link = mint_link(asset, request=request, audited=False)
            audio.update(url=link["url"], expires_in=link["expires_in"])
    return {
        "key": key,
        "stage": stage,
        "week": week,
        "title_en": payload["title_en"],
        "title_ur": payload["title_ur"],
        "body_en": payload["body_en"],
        "body_ur": payload["body_ur"],
        "source_name": payload["source_name"],
        "source_url": payload["source_url"],
        "audio_ur": audio,
    }


def register_kinds() -> None:
    register(TipKind())
    register(WeeklyContentKind())
