"""Data bounds: resolving the effective normal range, and changing it.

Resolution for each metric is patient -> location -> organisation -> platform
(decision D6). The platform level is not stored: it is the guideline table in
``momcare_model.safety_net`` (proposal P5), so a hospital can move a normal
range but never a severe line, and the effective bounds always say which level
they came from (``source_level``) and whether that is a custom one
(``is_custom``), as Neuro_RPM's DataBound API does.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Q
from rest_framework import serializers

from momcare_model import safety_net
from momcare_platform.modules.pregnancy.vitals.models import DataBound, DataBoundChange

PRECEDENCE = {DataBound.LEVEL_PATIENT: 3, DataBound.LEVEL_LOCATION: 2, DataBound.LEVEL_ORGANIZATION: 1}


def _number(value: Decimal | float | None) -> float | None:
    return None if value is None else float(value)


def effective_bounds(
    *,
    organization_id,
    location_id=None,
    patient_id=None,
    gestational_weeks: int | None = None,
) -> dict[str, dict[str, Any]]:
    """``{metric: {normal_min, normal_max, source_level, is_custom, ...}}`` for
    every safety-net metric, the most specific level winning.

    ``gestational_weeks`` only matters for hemoglobin's platform default (the
    trimester rule); a custom hemoglobin bound applies whatever the trimester.
    """
    levels = Q(location__isnull=True, patient__isnull=True)
    if location_id is not None:
        levels |= Q(location_id=location_id)
    if patient_id is not None:
        levels |= Q(patient_id=patient_id)
    rows = DataBound.objects.filter(levels, organization_id=organization_id).select_related("updated_by")

    chosen: dict[str, DataBound] = {}
    for row in rows:
        held = chosen.get(row.metric)
        if held is None or PRECEDENCE[row.level] > PRECEDENCE[held.level]:
            chosen[row.metric] = row

    result: dict[str, dict[str, Any]] = {}
    for metric in safety_net.METRICS:
        rule = safety_net.platform_rule(metric, gestational_weeks)
        entry: dict[str, Any] = {
            "metric": metric,
            "label": rule.label,
            "unit": rule.unit,
            "normal_min": rule.normal_min,
            "normal_max": rule.normal_max,
            "severe_low": rule.severe_low,
            "severe_high": rule.severe_high,
            "severe_high_operator": ">=" if rule.severe_high_inclusive else ">",
            "platform_normal_min": rule.normal_min,
            "platform_normal_max": rule.normal_max,
            "source_level": DataBound.LEVEL_PLATFORM,
            "is_custom": False,
            "updated_at": None,
            "updated_by_name": "",
        }
        custom = chosen.get(metric)
        if custom is not None:
            # A side the row leaves NULL keeps the platform line: rows saved
            # before hemoglobin's high side or diastolic's low side was checked
            # (21 Dec 2026) must not silence it -- the same merge the net does.
            low, high = safety_net.merged_bounds(rule, _number(custom.normal_min), _number(custom.normal_max))
            entry.update(
                normal_min=low,
                normal_max=high,
                source_level=custom.level,
                is_custom=True,
                updated_at=custom.updated_at,
                updated_by_name=custom.updated_by.get_full_name() if custom.updated_by else "",
            )
        result[metric] = entry
    return result


def bounds_for_scoring(bounds: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The slice the safety net and ``RiskAssessment.bounds_snapshot`` need --
    plain JSON values only."""
    return {
        metric: {
            "normal_min": entry["normal_min"],
            "normal_max": entry["normal_max"],
            "source_level": entry["source_level"],
        }
        for metric, entry in bounds.items()
    }


@transaction.atomic
def update_bounds(
    *,
    organization,
    items: list[dict[str, Any]],
    reason: str,
    actor,
    location=None,
    patient=None,
) -> list[DataBoundChange]:
    """Apply ``items`` (``[{metric, normal_min, normal_max}]``) at one level.

    Both values null resets the metric to the inherited bound. Every item is
    validated before anything is written, and a refused item refuses the whole
    request: a half-applied change to a patient's alarm lines is worse than
    none. Every real change -- and only a real change -- appends one
    ``DataBoundChange`` row.
    """
    level = (
        DataBound.LEVEL_PATIENT if patient else DataBound.LEVEL_LOCATION if location else DataBound.LEVEL_ORGANIZATION
    )

    errors: dict[str, list[str]] = {}
    seen: set[str] = set()
    for item in items:
        metric = item["metric"]
        if metric in seen:
            errors.setdefault(metric, []).append("This metric appears more than once.")
            continue
        seen.add(metric)
        low, high = item.get("normal_min"), item.get("normal_max")
        if low is None and high is None:
            continue  # a reset is always allowed
        problems = safety_net.validate_custom_bounds(
            metric,
            None if low is None else float(low),
            None if high is None else float(high),
        )
        if problems:
            errors.setdefault(metric, []).extend(problems)
    if errors:
        raise serializers.ValidationError({"bounds": errors})

    scope = {"organization": organization, "location": location, "patient": patient}
    changes: list[DataBoundChange] = []
    for item in items:
        metric = item["metric"]
        new_min, new_max = item.get("normal_min"), item.get("normal_max")
        existing = DataBound.objects.select_for_update().filter(metric=metric, **scope).first()
        old_min = existing.normal_min if existing else None
        old_max = existing.normal_max if existing else None
        if (old_min, old_max) == (new_min, new_max):
            continue

        if new_min is None and new_max is None:
            if existing is None:
                continue
            # A reset removes the override row; the history below is the record.
            existing.delete()
        elif existing is None:
            DataBound.objects.create(metric=metric, normal_min=new_min, normal_max=new_max, updated_by=actor, **scope)
        else:
            existing.normal_min = new_min
            existing.normal_max = new_max
            existing.updated_by = actor
            existing.save(update_fields=["normal_min", "normal_max", "updated_by", "updated_at"])

        changes.append(
            DataBoundChange.objects.create(
                level=level,
                metric=metric,
                old_min=old_min,
                old_max=old_max,
                new_min=new_min,
                new_max=new_max,
                reason=reason,
                changed_by=actor,
                **scope,
            ),
        )
    return changes
