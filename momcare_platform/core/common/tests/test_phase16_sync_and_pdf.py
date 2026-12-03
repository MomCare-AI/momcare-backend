"""The shared helpers of Phase 16 (design X7, X8): the offline sync pattern
and the Unicode PDF renderer."""

from __future__ import annotations

import gzip
import json
import uuid
from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from django.test import RequestFactory
from django.utils import timezone
from rest_framework import serializers

from momcare_platform.core.common import sync
from momcare_platform.core.common.pdf import render_pdf

factory = RequestFactory()


def body_request(payload, *, gzipped=False, raw=None):
    data = raw if raw is not None else json.dumps(payload).encode()
    if gzipped:
        return factory.post(
            "/x/", data=gzip.compress(data), content_type="application/json", HTTP_CONTENT_ENCODING="gzip"
        )
    return factory.post("/x/", data=data, content_type="application/json")


def error_of(result) -> Any:
    _data, error = result
    assert error is not None
    return error


def items(n):
    return [{"client_id": str(uuid.uuid4()), "value": i} for i in range(n)]


# ── Reading a batch ──────────────────────────────────────────────────────────


def test_a_gzipped_batch_reads_like_a_plain_one():
    batch = {"items": items(3)}
    plain, error = sync.read_batch(body_request(batch))
    zipped, error2 = sync.read_batch(body_request(batch, gzipped=True))
    assert error is None and error2 is None and plain == zipped == batch["items"]


def test_batch_limits_and_client_ids():
    assert error_of(sync.read_batch(body_request({"items": items(101)}))).status_code == 400
    assert error_of(sync.read_batch(body_request({"items": []}))).status_code == 400
    no_id = error_of(sync.read_batch(body_request({"items": [{"value": 1}]})))
    assert no_id.status_code == 400 and "client_id" in json.dumps(no_id.data)
    twice = str(uuid.uuid4())
    dup = error_of(sync.read_batch(body_request({"items": [{"client_id": twice}, {"client_id": twice}]})))
    assert dup.status_code == 400


def test_a_gzip_bomb_is_refused_after_decompression():
    bomb = json.dumps({"items": [{"client_id": str(uuid.uuid4()), "pad": "x" * (2 * 1024 * 1024)}]}).encode()
    assert error_of(sync.read_json_body(body_request(None, raw=bomb, gzipped=True))).status_code == 413


def test_nan_and_other_encodings_are_refused():
    assert error_of(sync.read_json_body(body_request(None, raw=b'{"items": [NaN]}'))).status_code == 400
    request = factory.post("/x/", data=b"{}", content_type="application/json", HTTP_CONTENT_ENCODING="br")
    assert error_of(sync.read_json_body(request)).status_code == 415


def test_client_times_from_30_days_back_to_5_minutes_ahead():
    now = timezone.now()
    assert sync.check_client_time(now - timedelta(days=29), now=now) is None
    assert sync.check_client_time(now + timedelta(minutes=4), now=now) is None
    assert "future" in str(sync.check_client_time(now + timedelta(minutes=6), now=now))
    assert "30 days" in str(sync.check_client_time(now - timedelta(days=31), now=now))
    assert sync.check_client_time(None) is not None
    assert "zone" in str(sync.check_client_time(now.replace(tzinfo=None), now=now))


def test_a_stale_base_is_a_conflict():
    now = timezone.now()
    assert sync.is_stale(now, now - timedelta(seconds=1)) is True
    assert sync.is_stale(now, None) is True
    assert sync.is_stale(now, now) is False


# ── Applying a batch ─────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_each_item_answers_created_duplicate_rejected_or_conflict():
    seen: set[str] = set()

    def handler(item):
        client_id = item["client_id"]
        if item.get("bad"):
            raise serializers.ValidationError({"value": ["Too high."]})
        if item.get("stale"):
            raise sync.SyncConflict({"value": 1})
        if client_id in seen:
            return sync.ItemResult(client_id, sync.DUPLICATE, id="stored")
        seen.add(client_id)
        return sync.ItemResult(client_id, sync.CREATED, id="new")

    batch = items(2)
    batch.append({**batch[0]})  # a replay of the first
    batch.append({"client_id": str(uuid.uuid4()), "bad": True})
    batch.append({"client_id": str(uuid.uuid4()), "stale": True})
    payload = sync.results_payload(sync.apply_batch(batch, handler))
    assert [r["status"] for r in payload["results"]] == ["created", "created", "duplicate", "rejected", "conflict"]
    assert payload["results"][3]["errors"] == {"value": ["Too high."]}
    assert payload["results"][4]["server"] == {"value": 1}
    assert payload["counts"] == {"created": 2, "duplicate": 1, "rejected": 1, "conflict": 1}


@pytest.mark.django_db
def test_a_bug_in_a_handler_is_not_filed_as_a_rejected_item():
    def handler(item):
        raise KeyError("bug")

    with pytest.raises(KeyError):
        sync.apply_batch(items(1), handler)


@pytest.mark.django_db
def test_find_or_create_returns_the_stored_row_on_a_replay_and_a_lost_race(make_hospital):
    from momcare_platform.core.organization.models import ModuleRegistry  # noqa: PLC0415

    org = make_hospital("Sync Hospital").org

    def create():
        return ModuleRegistry.objects.create(organization=org, module_key="nutrition", display_name="x")

    lookup = {"organization": org, "module_key": "nutrition"}
    first, created = sync.find_or_create(ModuleRegistry, lookup=lookup, create=create)
    again, created_again = sync.find_or_create(ModuleRegistry, lookup=lookup, create=create)
    assert created is True and created_again is False and again.pk == first.pk

    # The race: another request inserted it between our lookup and our insert.
    # Our lookup misses (simulated), our insert hits the unique constraint, and
    # the stored row comes back as a duplicate.
    real_filter = ModuleRegistry.objects.filter
    state = {"first": True}

    def flaky_filter(**kwargs):
        if state["first"]:
            state["first"] = False
            return ModuleRegistry.objects.none()
        return real_filter(**kwargs)

    with patch.object(ModuleRegistry.objects, "filter", side_effect=flaky_filter):
        winner, created_race = sync.find_or_create(ModuleRegistry, lookup=lookup, create=create)
    assert created_race is False and winner.pk == first.pk
    assert ModuleRegistry.objects.filter(organization=org).count() == 1


# ── PDF ──────────────────────────────────────────────────────────────────────


def test_pdfs_embed_a_unicode_font_and_render_latin_extended_names():
    pdf = render_pdf(
        "Antenatal summary",
        ["Patient: Şebnem Ağaoğlu-Łukasz Ćwik", "Hospital: Hôpital Saint-Éloi"],
        [(["Name", "Value"], [["Żaneta", "Ő ű ğ ş"]])],
    )
    assert pdf.startswith(b"%PDF")
    # The embedded TrueType font carries the text (ReportLab still declares its
    # default Helvetica resource, unused by any paragraph).
    assert b"DejaVuSans" in pdf
    assert b"/FontFile2" in pdf  # an embedded TrueType program
