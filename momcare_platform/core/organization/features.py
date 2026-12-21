"""Feature switches per hospital (Phase 16, design X6 / A2).

The one list of switchable (and locked) feature keys. A hospital's switches are
``ModuleRegistry`` rows, read with these semantics:

- **no row = on.** The live portal keeps working for every hospital that was
  never touched, and a new feature is on wherever it ships;
- a row with ``is_active=False`` switches that feature **off** for that
  hospital;
- a **locked** feature can never be switched off (sign-in, readings, risk and
  the safety net, alerts and escalation, danger-sign reports, SOS, emergency
  contacts, consents, data rights, notifications): it is listed so the console
  can show it, and the service refuses an "off" for it;
- a feature is effective only when every feature it ``depends_on`` is too.

Enforcement lives in ``core/common/gating.py`` (``FeatureGatedView`` on views,
``feature_enabled``/``require_feature`` in tasks and sweeps); refusal is 403
``feature_disabled``. The env-driven app switches (``MOMCARE_APP_FEATURE_KEYS``)
stay the *global* rollout switch for the patient app: her ``features`` map is
global-on AND hospital-on for a feature that names an ``app_key``.

Who switches: the platform admin only (console, audited). Hospital admins read.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Feature:
    key: str
    label: str
    description: str
    depends_on: tuple[str, ...] = ()
    # Never switchable: a safety feature, or one the rest of the record needs.
    locked: bool = False
    # The global rollout switch in MOMCARE_APP_FEATURE_KEYS this feature also
    # needs before her app may show it (None = no app counterpart).
    app_key: str | None = None


FEATURES: tuple[Feature, ...] = (
    # ── Locked: safety features and the record itself ─────────────────────────
    Feature("sign_in", "Sign-in and accounts", "Logging in, sessions, password resets.", locked=True),
    Feature("patients", "Patients and pregnancies", "The patient record and its pregnancy episodes.", locked=True),
    Feature("readings", "Readings", "Recording vitals by hand, from a band or a verified lab report.", locked=True),
    Feature("risk_scoring", "Risk and safety net", "The risk model and the guideline safety net.", locked=True),
    Feature("alerts", "Alerts and escalation", "Alerts and the three-tier escalation ladder.", locked=True),
    Feature("symptom_reports", "Danger-sign reports", "Her danger-sign reports and their alerts.", locked=True),
    Feature("emergencies", "SOS and emergencies", "Her SOS and ambulance requests.", locked=True),
    Feature("emergency_contacts", "Emergency contacts", "Her emergency contacts.", locked=True),
    Feature("consents", "Consents", "Recording and withdrawing her consents.", locked=True),
    Feature("data_rights", "Data export and account closure", "Her data export and account closure.", locked=True),
    Feature("notifications", "Notifications", "In-app notifications and alert emails.", locked=True),
    # Phase 18 (design C3): the birth record, newborns, postnatal contacts and
    # discharge are the episode itself -- listed, never switchable.
    Feature(
        "postnatal_care",
        "Birth, postnatal care and discharge",
        "The birth record and newborns, postnatal visits and their WHO schedule, and ending the episode.",
        locked=True,
    ),
    # ── Switchable (existing features, registered in Phase 16) ────────────────
    Feature("nutrition", "Daily food log", "Her food log and nutrition score; the staff food-log views."),
    Feature(
        "meal_photo_ai",
        "Meal photo recognition",
        "Meal photos and their AI food recognition (the typed food log stays).",
        depends_on=("nutrition",),
    ),
    Feature(
        "lab_documents",
        "Lab report uploads and review",
        "Her lab-report uploads and the clinicians' lab review queue.",
        app_key="documents",
    ),
    Feature("ai_summary", "AI patient summary", "The AI-written patient summary for staff."),
    Feature(
        "ai_care_plans",
        "AI weekly care plans",
        "AI-written weekly nutrition/exercise plans and reading advice. Off: the plan keeps its safe "
        "generic baseline, medicines and notes; nothing is sent to the AI service.",
    ),
    Feature("appointments", "Appointments", "Availability slots, bookings and appointment reminders."),
    Feature("population_insight", "Population insight", "The AI population paragraph in reports."),
    Feature("report_exports", "Report exports", "Report and patient-list file exports."),
    Feature(
        "ngo_band_applications",
        "NGO band applications",
        "Applying to an NGO's band programme (hospital-raised, and hers once she is enrolled).",
        app_key="ngo_band_application",
    ),
    # ── Phase 16 ──────────────────────────────────────────────────────────────
    Feature(
        "antenatal_visits",
        "Antenatal visits",
        "The structured antenatal visit form, weight-gain chart, her visit list and (Phase 17) the WHO "
        "eight-contact schedule with its checklist and overdue-contact care activity (readings stay on).",
    ),
    # ── Phase 17 ──────────────────────────────────────────────────────────────
    Feature(
        "clinical_reminders",
        "Clinical reminders",
        "GDM screen, aspirin eligibility review, tetanus doses and IFA counselling reminders, their care "
        "activities and dashboard counts. Never prescribes or orders anything.",
    ),
    Feature(
        "clinical_tasks",
        "Task inbox and shift handover",
        "Clinicians' tasks (assigned, due, completed) and SBAR shift handovers.",
    ),
    # ── Phase 18 ──────────────────────────────────────────────────────────────
    Feature(
        "mental_health_screening",
        "Mental-health screening",
        "EPDS and PHQ-9 screening (by a clinician, and hers in the app), their follow-up and care activity. "
        "Off: no new screening; a self-harm answer already given has raised its alert as usual.",
        app_key="mental_health_self_screening",
    ),
    Feature(
        "printouts",
        "Printable antenatal card and discharge summary",
        "PDF antenatal cards and discharge summaries, for staff and for her own copy.",
    ),
    # ── Phase 19 ──────────────────────────────────────────────────────────────
    # Each is also a global rollout key of her app (same name). Switching one
    # off never silences a danger sign: "my-symptoms" and SOS are locked.
    Feature(
        "fetal_movements",
        "Baby-movement log",
        "Her baby-movement log (no kick-count limit; any 'less than usual' raises the usual danger-sign alert) "
        "and the staff view of it.",
        app_key="fetal_movements",
    ),
    Feature(
        "contraction_timer",
        "Contraction timer",
        "Saving her contraction-timer sessions (arithmetic and sourced guidance only, no alert) and the staff "
        "view of them.",
        app_key="contraction_timer",
    ),
    Feature(
        "birth_plan",
        "Birth plan",
        "Her birth preparedness and complication readiness plan, read and reviewed by her care team.",
        app_key="birth_plan",
    ),
    Feature(
        "family_access",
        "Family access",
        "Read-only family access to five fixed views of her pregnancy (never readings, risk or mental health). "
        "Off: no new invitation and every family view of her answers 403.",
        app_key="family_access",
    ),
    Feature(
        "teleconsult",
        "Teleconsult (video) appointments",
        "Video appointment slots and their join links (a link only; no chat, no recording).",
        depends_on=("appointments",),
        app_key="teleconsult",
    ),
    # ── Phase 20 ──────────────────────────────────────────────────────────────
    Feature(
        "weekly_content",
        "Weekly pregnancy content",
        "Her week-by-week pregnancy and postnatal content in English and Urdu, with its Urdu recording where "
        "one exists (platform content, reviewed before publication; never clinical advice for her).",
        app_key="weekly_content",
    ),
    # ── Phase 21 ──────────────────────────────────────────────────────────────
    Feature(
        "community_referrals",
        "Community referrals from NGOs",
        "Receiving NGOs' community referrals (their inbox, enrolling a referred woman through the onboarding "
        "form, the outcome sent back). Off: NGOs cannot choose this hospital and its referral inbox answers "
        "403; referrals already received are kept.",
    ),
    # ── Phase 23 ──────────────────────────────────────────────────────────────
    Feature(
        "bulk_import",
        "Bulk onboarding by CSV",
        "Inviting staff and registering patients from a CSV file (a dry run first; every row through the same "
        "checks as the single forms). Off: the import endpoints answer 403; one-by-one onboarding is unchanged.",
    ),
    # ── Her AI assistant (21 Dec 2026) ────────────────────────────────────────
    # Before enrolment only the global rollout key applies (no hospital).
    Feature(
        "ai_assistant",
        "AI assistant in her app",
        "Her general pregnancy questions answered by an AI model, with her consent (never a diagnosis or a "
        "dose; danger signs and self-harm words are answered by the app's own text, never the AI). Off: her "
        "questions answer 403; danger-sign reports and SOS are unchanged.",
        app_key="ai_assistant",
    ),
    # ── Care messaging (21 Dec 2026) ──────────────────────────────────────────
    Feature(
        "care_messages",
        "Messages with her care team",
        "Two-way messages between an enrolled woman and her care team: each of her messages becomes a task "
        "for a named person, due within 24 hours; danger words flag it urgent and tell the team at once (no "
        "alert: danger-sign reports and SOS stay the urgent route). Off: the message endpoints answer 403; "
        "open message tasks stay in the task inbox.",
        app_key="care_messages",
    ),
)

BY_KEY: dict[str, Feature] = {feature.key: feature for feature in FEATURES}
LOCKED_KEYS = frozenset(feature.key for feature in FEATURES if feature.locked)
SWITCHABLE_KEYS = frozenset(feature.key for feature in FEATURES if not feature.locked)

_CACHE_PREFIX = "features:org:"


class UnknownFeature(KeyError):
    pass


def get(key: str) -> Feature:
    try:
        return BY_KEY[key]
    except KeyError:
        raise UnknownFeature(key) from None


def _cache_key(organization_id) -> str:
    return f"{_CACHE_PREFIX}{organization_id}"


def clear_cache(organization_id) -> None:
    try:
        cache.delete(_cache_key(organization_id))
    except Exception:  # noqa: BLE001 - a cache hiccup must not fail a save
        logger.warning("Could not clear the feature-switch cache", exc_info=True)


def disabled_keys(organization_id) -> frozenset[str]:
    """The keys this hospital has switched off (stored rows only, before
    dependencies). Cached for ``ORG_STATUS_CACHE_SECONDS`` like the
    hospital's status, cleared whenever a switch row is saved.

    Read under the bypass with an explicit hospital filter: this runs from
    requests, tasks and sweeps alike (a worker has no tenant), and it reads
    nothing but that one hospital's switch rows."""
    if organization_id is None:
        return frozenset()
    key = _cache_key(organization_id)
    try:
        cached = cache.get(key)
    except Exception:  # noqa: BLE001
        cached = None
    if cached is not None:
        return frozenset(cached)

    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.organization.models import ModuleRegistry  # noqa: PLC0415

    with bypass_rls():
        stored = frozenset(
            ModuleRegistry.objects.filter(organization_id=organization_id, is_active=False).values_list(
                "module_key", flat=True
            )
        )
    # A locked key can never be off, even if a row somehow says so.
    stored = frozenset(k for k in stored if k not in LOCKED_KEYS)
    try:
        cache.set(key, sorted(stored), getattr(settings, "ORG_STATUS_CACHE_SECONDS", 30))
    except Exception:  # noqa: BLE001
        logger.warning("Could not cache the feature switches", exc_info=True)
    return stored


def _effective(key: str, off: frozenset[str], seen: frozenset[str] = frozenset()) -> bool:
    feature = get(key)
    if feature.locked:
        return True
    if key in off:
        return False
    return all(_effective(parent, off, seen | {key}) for parent in feature.depends_on if parent not in seen)


def is_enabled(key: str, organization_id) -> bool:
    """Is ``key`` on for this hospital? A caller with no hospital (a platform
    admin, a woman before enrolment, an NGO member) has nothing to switch: on."""
    if organization_id is None:
        return True
    return _effective(key, disabled_keys(organization_id))


def features_for(organization_id, *, for_app: bool = False) -> dict[str, bool]:
    """``{key: on?}`` for every catalogue key. ``for_app``: her app's view,
    where a feature with an ``app_key`` also needs the global rollout switch."""
    off = disabled_keys(organization_id) if organization_id is not None else frozenset()
    global_on = set(getattr(settings, "MOMCARE_APP_FEATURES_ENABLED", []))
    result = {}
    for feature in FEATURES:
        on = _effective(feature.key, off)
        if for_app and feature.app_key is not None:
            on = on and feature.app_key in global_on
        result[feature.key] = on
    return result


def feature_rows(organization_id, *, with_actor: bool = False) -> list[dict]:
    """Every catalogue feature for one hospital, for the console and the
    hospital's own settings page: the stored switch, the effective value
    (dependencies included) and the last change. ``with_actor`` adds who
    switched it (console only). Read under the bypass with an explicit filter."""
    from momcare_platform.core.common.rls import bypass_rls  # noqa: PLC0415
    from momcare_platform.core.organization.models import ModuleRegistry  # noqa: PLC0415

    with bypass_rls():
        rows = {
            row.module_key: row
            for row in ModuleRegistry.objects.filter(organization_id=organization_id).select_related("changed_by")
        }
    off = frozenset(k for k, row in rows.items() if not row.is_active and k not in LOCKED_KEYS)
    out = []
    for feature in FEATURES:
        row = rows.get(feature.key)
        item = {
            "key": feature.key,
            "label": feature.label,
            "description": feature.description,
            "locked": feature.locked,
            "depends_on": list(feature.depends_on),
            "enabled": feature.locked or feature.key not in off,
            "effective": _effective(feature.key, off),
            "reason": row.reason if row is not None else "",
            "changed_at": row.changed_at if row is not None else None,
        }
        if with_actor:
            item["changed_by"] = getattr(row.changed_by, "email", None) if row is not None else None
        out.append(item)
    return out


def catalogue() -> list[dict]:
    return [
        {
            "key": feature.key,
            "label": feature.label,
            "description": feature.description,
            "locked": feature.locked,
            "depends_on": list(feature.depends_on),
            "app_key": feature.app_key,
        }
        for feature in FEATURES
    ]
