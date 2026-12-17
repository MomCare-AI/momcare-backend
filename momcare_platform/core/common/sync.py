"""The offline sync pattern (Phase 16, design X7) -- one helper for every
offline-capable write the field app and her app will send in batches
(home visits, screenings, movement logs, ambulance positions: Phases 19-22).

Generalised from band windows (Phase 5), which are idempotent on
``(device, window_start)``:

- every item carries a **client-generated UUID** ``client_id``; a unique
  constraint on (tenant column, author or owner, ``client_id``) makes a
  replay find the stored row and answer ``duplicate`` instead of writing it
  twice (``find_or_create``);
- a batch is **at most 100 items and 1 MB after decompression**, gzip
  accepted (``read_json_body``, the band upload's reader, now shared);
- **each item in its own savepoint** (``apply_batch``): one bad item is
  ``rejected`` with field errors, the rest still land; the answer lists every
  item as ``created | duplicate | rejected | conflict``;
- client times are accepted **from 30 days back to 5 minutes ahead**
  (``check_client_time``; the same skew rule as ``recorded_at``);
- observations are immutable once synced (a correction is a new row naming
  the one it corrects); an editable record carries ``base_updated_at`` and a
  stale base is a ``conflict`` answered with the server's copy
  (``is_stale``).

First used by the NGO field app (Phase 21, ``POST /api/ngo/field/sync/``).
"""

from __future__ import annotations

import gzip
import json
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response

MAX_ITEMS = 100
MAX_BODY_BYTES = 1024 * 1024
CLIENT_TIME_PAST = timedelta(days=30)
CLIENT_TIME_FUTURE = timedelta(minutes=5)

CREATED = "created"
DUPLICATE = "duplicate"
REJECTED = "rejected"
CONFLICT = "conflict"
STATUSES = (CREATED, DUPLICATE, REJECTED, CONFLICT)


def read_json_body(request, *, max_bytes: int = MAX_BODY_BYTES) -> tuple[Any, Response | None]:
    """The JSON body, gunzipped when ``Content-Encoding: gzip``, capped at
    ``max_bytes`` *after* decompression (a small gzip can expand to
    gigabytes). NaN/Infinity are refused: they are not JSON, and a NaN
    compares false with every limit, so it would slip past plausibility.
    Returns ``(data, None)`` or ``(None, error response)``."""
    raw = request.body
    if len(raw) > max_bytes:
        return None, Response({"detail": "Request body too large."}, status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
    encoding = (request.headers.get("Content-Encoding") or "").strip().lower()
    if encoding == "gzip":
        try:
            inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
            raw = inflater.decompress(raw, max_bytes + 1)
        except zlib.error, gzip.BadGzipFile, EOFError:
            return None, Response({"detail": "The gzip body could not be read."}, status=status.HTTP_400_BAD_REQUEST)
        if len(raw) > max_bytes or inflater.unconsumed_tail:
            return None, Response(
                {"detail": "Request body too large once decompressed."},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        if not inflater.eof:
            return None, Response({"detail": "The gzip body is incomplete."}, status=status.HTTP_400_BAD_REQUEST)
    elif encoding not in ("", "identity"):
        return None, Response(
            {"detail": "Only gzip content encoding is accepted."},
            status=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )

    def _no_constants(name):
        raise ValueError(f"{name} is not allowed")

    try:
        body = json.loads(raw, parse_constant=_no_constants)
        # A lone surrogate ("\ud800") parses but cannot be stored or answered in
        # UTF-8: it was a 500 for the whole batch (or for the response echoing it).
        json.dumps(body, ensure_ascii=False).encode("utf-8")
    except ValueError, UnicodeError, RecursionError:  # RecursionError: 100k nested "["
        return None, Response({"detail": "The body is not valid JSON."}, status=status.HTTP_400_BAD_REQUEST)
    return body, None


def read_batch(request, *, key: str = "items", max_items: int = MAX_ITEMS) -> tuple[list[dict], Response | None]:
    """``{"items": [...]}`` with 1..``max_items`` objects, each with a UUID
    ``client_id`` (unique inside the batch)."""
    body, error = read_json_body(request)
    if error is not None:
        return [], error
    items = body.get(key) if isinstance(body, dict) else None
    if not isinstance(items, list) or not items:
        return [], Response({key: [f"Send a non-empty list of {key}."]}, status=status.HTTP_400_BAD_REQUEST)
    if len(items) > max_items:
        return [], Response(
            {key: [f"At most {max_items} {key} per batch; send the rest in another."]},
            status=status.HTTP_400_BAD_REQUEST,
        )
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            return [], Response({key: {str(index): ["Each item must be an object."]}}, status=400)
        client_id = parse_client_id(item.get("client_id"))
        if client_id is None:
            return [], Response(
                {key: {str(index): {"client_id": ["A UUID made by the app is required."]}}}, status=400
            )
        if str(client_id) in seen:
            return [], Response({key: {str(index): {"client_id": ["Sent twice in this batch."]}}}, status=400)
        seen.add(str(client_id))
    return items, None


def parse_client_id(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError, AttributeError:
        return None


def check_client_time(value: datetime | None, *, now: datetime | None = None) -> str | None:
    """None when ``value`` is acceptable; else the reason it is not."""
    if value is None:
        return "A time is required."
    if timezone.is_naive(value):
        return "The time must carry its zone (ISO 8601 with an offset)."
    now = now or timezone.now()
    if value > now + CLIENT_TIME_FUTURE:
        return "This time is in the future."
    if value < now - CLIENT_TIME_PAST:
        return f"This is older than {CLIENT_TIME_PAST.days} days; it can no longer be synced."
    return None


def is_stale(server_updated_at: datetime, base_updated_at: datetime | None) -> bool:
    """An edit made on a copy older than the server's is a conflict (an absent
    base counts as stale: the app must say which version it edited)."""
    return base_updated_at is None or base_updated_at < server_updated_at


@dataclass
class ItemResult:
    client_id: str
    status: str
    id: str | None = None
    errors: Any = None
    server: dict | None = None
    # Phase 21: what the app should show for a stored item (a home visit's
    # danger-sign advice, a screening's level) -- the same for a duplicate.
    data: dict | None = None

    def as_dict(self) -> dict:
        out: dict[str, Any] = {"client_id": self.client_id, "status": self.status}
        if self.id is not None:
            out["id"] = self.id
        if self.errors is not None:
            out["errors"] = self.errors
        if self.server is not None:
            out["server"] = self.server
        if self.data is not None:
            out["data"] = self.data
        return out


class SyncConflict(Exception):
    """Raised by a handler for a stale edit; ``server`` is the current copy."""

    def __init__(self, server: dict | None = None):
        super().__init__("stale edit")
        self.server = server or {}


def find_or_create(model, *, lookup: dict, create: Callable[[], Any]) -> tuple[Any, bool]:
    """The stored row for ``lookup`` (which includes ``client_id``), or a new
    one from ``create()``. A concurrent insert of the same item loses the race
    on the unique constraint and returns the winner (``created=False``)."""
    existing = model.objects.filter(**lookup).first()
    if existing is not None:
        return existing, False
    try:
        with transaction.atomic():
            return create(), True
    except IntegrityError:
        winner = model.objects.filter(**lookup).first()
        if winner is None:
            raise
        return winner, False


def _errors_of(exc: Exception):
    if isinstance(exc, DRFValidationError):
        return exc.detail
    if isinstance(exc, DjangoValidationError):
        return exc.message_dict if hasattr(exc, "error_dict") else exc.messages
    return [str(exc)]


def apply_batch(items: list[dict], handler: Callable[[dict], ItemResult]) -> list[ItemResult]:
    """Run ``handler`` on each item in its own savepoint. A validation error is
    ``rejected`` (with its field errors), a ``SyncConflict`` is ``conflict``;
    anything else propagates (a bug must fail loudly, not be filed as a
    rejected item)."""
    results = []
    for item in items:
        client_id = str(item.get("client_id"))
        try:
            try:
                with transaction.atomic():
                    result = handler(item)
            except IntegrityError:
                # A retried batch racing the first copy (review batch 45): its
                # "stored?" lookup ran before the first committed, so its insert
                # hit the unique index. Run the item once more: the lookup now
                # finds the stored row and answers ``duplicate``. A second
                # IntegrityError is a real one and fails loudly.
                with transaction.atomic():
                    result = handler(item)
        except (DRFValidationError, DjangoValidationError) as exc:
            result = ItemResult(client_id, REJECTED, errors=_errors_of(exc))
        except SyncConflict as exc:
            result = ItemResult(client_id, CONFLICT, server=exc.server)
        results.append(result)
    return results


def results_payload(results: list[ItemResult]) -> dict:
    counts = dict.fromkeys(STATUSES, 0)
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return {"results": [r.as_dict() for r in results], "counts": counts}
