"""The field app's batch sync (Phase 21, design N1 / X7).

``POST /api/ngo/field/sync/`` takes up to 100 items (1 MB, gzip accepted) and
runs each in its own savepoint through ``core/common/sync.py``. Item types:

- ``member``: register a woman (with her consent), or edit one (``id`` +
  ``base_updated_at``; a stale base is a ``conflict`` with the server's copy);
- ``consent``: a change of her NGO-side consent;
- ``visit``: a home visit, with its check-in, checklist answers, danger signs,
  an optional nested ``screening`` and, when its outcome is ``referral``, the
  ``referral`` to send;
- ``screening``: a screening on its own;
- ``referral``: a referral on its own;
- ``survey_response``: an answer to one of the NGO's surveys;
- ``camp_screening`` (Phase 22): one woman's measurements at one of the NGO's
  camps -- a woman of the register (``member`` / ``member_client_id``) or an
  anonymous walk-in (``walk_in: true``);
- ``distribution`` (Phase 22): supplies handed out (to a woman, at a home
  visit or at a camp), recorded in the NGO's stock ledger.

A visit, screening, referral or answer may name a woman registered earlier --
in this batch or an earlier one -- by the ``member_client_id`` the app gave
her. Every item carries its own ``client_id``; a replay answers ``duplicate``
with the stored row's id (and, for a visit, the same advice). A refused item
is ``rejected`` with its field errors and nothing of it is kept: the app keeps
it to correct and resend.
"""

from __future__ import annotations

import uuid

from django.db import transaction
from rest_framework.exceptions import ValidationError

from momcare_platform.core.common import sync
from momcare_platform.modules.pregnancy.community import referrals, services
from momcare_platform.modules.pregnancy.community.api.serializers import (
    AcknowledgementSerializer,
    CheckinSerializer,
    ConsentChangeSerializer,
    MemberCreateSerializer,
    MemberUpdateSerializer,
    ReferralBlockSerializer,
    ReferralCreateSerializer,
    ScreeningValuesSerializer,
    client_time,
)
from momcare_platform.modules.pregnancy.community.models import (
    VIA_FIELD_APP,
    CommunityConsentEvent,
    CommunityMember,
    HomeVisit,
    ScreeningResult,
    VisitChecklist,
)
from momcare_platform.modules.pregnancy.symptoms import catalogue

ITEM_TYPES = (
    "member",
    "consent",
    "visit",
    "screening",
    "referral",
    "survey_response",
    "camp_screening",
    "distribution",
)
OUTCOMES = tuple(code for code, _ in HomeVisit.OUTCOME_CHOICES)


def _refuse(exc: services.CommunityError) -> ValidationError:
    return ValidationError({exc.field or "detail": [str(exc)], "code": exc.code})


def _valid(serializer):
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def _nested(serializer, key: str):
    """Validate a nested block; its errors come back under ``key``."""
    if not serializer.is_valid():
        raise ValidationError({key: serializer.errors})
    return serializer.validated_data


def _derived(client_id, what: str) -> uuid.UUID:
    """A nested row's own client id, derived from its parent's: a replayed
    visit never makes its screening or referral twice."""
    return uuid.uuid5(client_id, what)


class FieldSync:
    def __init__(self, user):
        self.user = user
        self.ngo = user.ngo

    # ── Dispatch ────────────────────────────────────────────────────────────

    def handle(self, item: dict) -> sync.ItemResult:
        kind = item.get("type")
        if kind not in ITEM_TYPES:
            raise ValidationError({"type": [f"Unknown item type. Use one of: {', '.join(ITEM_TYPES)}."]})
        client_id = sync.parse_client_id(item.get("client_id"))
        assert client_id is not None  # noqa: S101 - read_batch checked every client id
        try:
            return getattr(self, f"_{kind}")(item, client_id)
        except services.CommunityError as exc:
            raise _refuse(exc) from None

    def run(self, items: list[dict]) -> dict:
        return sync.results_payload(sync.apply_batch(items, self.handle))

    # ── Lookups (scoped: this NGO, and for a field worker their own women) ──

    def _members(self):
        return services.members_for(self.user, CommunityMember.objects.filter(ngo=self.ngo))

    def member_of(self, item: dict, *, field: str = "member") -> CommunityMember:
        if item.get(field):
            pk = sync.parse_client_id(item[field])
            member = self._members().filter(pk=pk).first() if pk else None
        elif item.get("member_client_id"):
            pk = sync.parse_client_id(item["member_client_id"])
            member = (
                CommunityMember.objects.filter(ngo=self.ngo, created_by=self.user, client_id=pk).first()
                if pk
                else None
            )
        else:
            raise ValidationError({"member": ["Name the woman: member (id) or member_client_id."]})
        if member is None:
            raise ValidationError({"member": ["Not found among your community members."]})
        return member

    def _needs_consent(self, member: CommunityMember) -> None:
        if not services.outreach_consent_held(member):
            raise ValidationError(
                {"member": ["Her consent to the NGO keeping her details is withdrawn."], "code": "consent_withdrawn"}
            )

    # ── Items ───────────────────────────────────────────────────────────────

    def _member(self, item: dict, client_id) -> sync.ItemResult:
        context = {"default_country": self.ngo.country_code}
        if item.get("id"):
            # Review batch 58: an edit already applied answers as such before any
            # check, like a create below: a lost answer retried after the month
            # moved (or after she was reassigned) came back "rejected" for an edit
            # the server had stored.
            pk = sync.parse_client_id(item["id"])
            applied = (
                CommunityMember.objects.filter(ngo=self.ngo, pk=pk, last_edit_client_id=client_id).first()
                if pk
                else None
            )
            if applied is not None:
                return sync.ItemResult(
                    str(client_id), sync.DUPLICATE, id=str(applied.pk), data={"updated_at": applied.updated_at}
                )
            member = self.member_of(item, field="id")
            data = _valid(MemberUpdateSerializer(data=item, partial=True, context=context))
            base = data.pop("base_updated_at", None)
            if base is None:
                raise ValidationError({"base_updated_at": ["Send the updated_at of the copy you edited."]})
            try:
                member, applied = services.update_member(
                    member, data=data, by=self.user, base_updated_at=base, edit_client_id=client_id
                )
            except services.StaleEdit:
                fresh = CommunityMember.objects.select_related("admin1", "admin2", "assigned_worker").get(pk=member.pk)
                raise sync.SyncConflict(server=services.member_payload(fresh)) from None
            status = sync.CREATED if applied else sync.DUPLICATE
            return sync.ItemResult(str(client_id), status, id=str(member.pk), data={"updated_at": member.updated_at})
        # A replay answers its stored row before any check: a lost answer
        # retried after midnight was refused (the expected month had moved).
        stored = CommunityMember.objects.filter(ngo=self.ngo, created_by=self.user, client_id=client_id).first()
        if stored is not None:
            return sync.ItemResult(
                str(client_id), sync.DUPLICATE, id=str(stored.pk), data={"updated_at": stored.updated_at}
            )
        data = _valid(MemberCreateSerializer(data=item, context=context))
        consent = data.pop("consent")
        member, created = services.create_member(
            self.ngo, data=data, consent=consent, by=self.user, via=VIA_FIELD_APP, client_id=client_id
        )
        return sync.ItemResult(
            str(client_id),
            sync.CREATED if created else sync.DUPLICATE,
            id=str(member.pk),
            data={"updated_at": member.updated_at},
        )

    def _consent(self, item: dict, client_id) -> sync.ItemResult:
        stored = CommunityConsentEvent.objects.filter(ngo=self.ngo, recorded_by=self.user, client_id=client_id).first()
        if stored is not None:  # a replay: stored, even if she is no longer on this worker's list
            return sync.ItemResult(str(client_id), sync.DUPLICATE, id=str(stored.pk))
        member = self.member_of(item)
        data = _valid(ConsentChangeSerializer(data=item))
        with transaction.atomic():
            event, created = services.record_consent(
                member,
                purpose=data["purpose"],
                status=data["status"],
                text_version=data["text_version"],
                method=data["method"],
                by=self.user,
                via=VIA_FIELD_APP,
                recorded_at=data.get("recorded_at"),
                client_id=client_id,
            )
        return sync.ItemResult(str(client_id), sync.CREATED if created else sync.DUPLICATE, id=str(event.pk))

    def _screening(self, item: dict, client_id) -> sync.ItemResult:
        stored = ScreeningResult.objects.filter(ngo=self.ngo, worker=self.user, client_id=client_id).first()
        if stored is not None:
            return self._screening_result(stored, client_id, created=False)
        member = self.member_of(item)
        self._needs_consent(member)
        values = _valid(ScreeningValuesSerializer(data=item))
        visit = None
        if item.get("visit") or item.get("visit_client_id"):
            lookup = (
                {"pk": sync.parse_client_id(item["visit"])}
                if item.get("visit")
                else {"client_id": sync.parse_client_id(item["visit_client_id"]), "worker": self.user}
            )
            visit = HomeVisit.objects.filter(ngo=self.ngo, member=member, **lookup).first()
            if visit is None:
                raise ValidationError({"visit": ["Not found for this woman."]})
        corrects = self._corrected(ScreeningResult, item, member)
        screening, created = services.create_screening(
            ngo_id=self.ngo.pk,
            member=member,
            worker=self.user,
            client_id=client_id,
            measured_at=values.pop("measured_at", None) or _now(),
            values=values,
            visit=visit,
            corrects=corrects,
        )
        return self._screening_result(screening, client_id, created=created)

    def _screening_result(self, screening: ScreeningResult, client_id, *, created: bool) -> sync.ItemResult:
        return sync.ItemResult(
            str(client_id),
            sync.CREATED if created else sync.DUPLICATE,
            id=str(screening.pk),
            data={
                "level": screening.level or None,
                "reasons": screening.reasons,
                "suggested_referral": services.SUGGESTED.get(screening.level),
            },
        )

    def _corrected(self, model, item: dict, member: CommunityMember):
        if not item.get("corrects"):
            return None
        pk = sync.parse_client_id(item["corrects"])
        row = model.objects.filter(pk=pk, ngo=self.ngo, member=member).first() if pk else None
        if row is None:
            raise ValidationError({"corrects": ["The row it corrects was not found for this woman."]})
        return row

    def _visit(self, item: dict, client_id) -> sync.ItemResult:
        stored = HomeVisit.objects.filter(ngo=self.ngo, worker=self.user, client_id=client_id).first()
        if stored is not None:
            return self._visit_result(stored, client_id, created=False)
        member = self.member_of(item)
        self._needs_consent(member)
        visited_at = _datetime(item.get("visited_at"), "visited_at")
        try:
            client_time(visited_at)
        except ValidationError as exc:
            raise ValidationError({"visited_at": exc.detail}) from None
        phase = item.get("phase") or "antenatal"
        if phase not in ("antenatal", "postnatal"):
            raise ValidationError({"phase": ["antenatal or postnatal."]})
        signs, severity = services.clean_danger_signs(item.get("danger_signs"), phase)
        checklist = None
        if item.get("checklist"):
            pk = sync.parse_client_id(item["checklist"])
            checklist = (
                VisitChecklist.objects.filter(pk=pk, ngo=self.ngo).exclude(status=VisitChecklist.STATUS_DRAFT).first()
                if pk
                else None
            )
            if checklist is None:
                raise ValidationError({"checklist": ["Not one of your NGO's published checklists."]})
        answers = services.clean_answers(checklist, item.get("answers"))
        checkin = _nested(CheckinSerializer(data=item.get("checkin") or {"method": "none"}), "checkin")
        outcome = item.get("outcome") or HomeVisit.OUTCOME_NONE
        if outcome not in OUTCOMES:
            raise ValidationError({"outcome": [f"One of: {', '.join(OUTCOMES)}."]})
        notes = item.get("notes") or ""
        if not isinstance(notes, str) or len(notes) > 1000:
            raise ValidationError({"notes": ["Text of at most 1000 characters."]})
        distance = far = None
        if checkin.get("latitude") is not None and member.home_latitude is not None:
            distance = services.distance_m(
                checkin["latitude"], checkin["longitude"], member.home_latitude, member.home_longitude
            )
            far = distance > services.FAR_FROM_HOME_METRES
        visit = HomeVisit.objects.create(
            ngo=self.ngo,
            member=member,
            worker=self.user,
            client_id=client_id,
            visited_at=visited_at,
            checkin_method=checkin["method"],
            checkin_latitude=checkin.get("latitude"),
            checkin_longitude=checkin.get("longitude"),
            checkin_accuracy_m=checkin.get("accuracy_m"),
            checkin_captured_at=checkin.get("captured_at"),
            distance_from_home_m=distance,
            far_from_home=far,
            checklist=checklist,
            answers=answers,
            phase=phase,
            danger_signs=signs,
            danger_severity=severity,
            outcome=outcome,
            notes=notes.strip(),
            corrects=self._corrected(HomeVisit, item, member),
        )
        screening = None
        if item.get("screening"):
            values = _nested(ScreeningValuesSerializer(data=item["screening"]), "screening")
            screening, _ = services.create_screening(
                ngo_id=self.ngo.pk,
                member=member,
                worker=self.user,
                client_id=_derived(client_id, "screening"),
                measured_at=values.pop("measured_at", None) or visited_at,
                values=values,
                visit=visit,
            )
        if outcome == HomeVisit.OUTCOME_REFERRAL:
            if not isinstance(item.get("referral"), dict):
                raise ValidationError({"referral": ["A visit whose outcome is referral carries the referral."]})
            block = _nested(ReferralBlockSerializer(data=item["referral"]), "referral")
            ack = _nested(AcknowledgementSerializer(data=block["consent"]), "consent")
            try:
                referrals.send(
                    ngo=self.ngo,
                    member=member,
                    to_organization_id=block["to_organization"],
                    to_location_id=block.get("to_location"),
                    urgency=block["urgency"],
                    signs=signs,
                    screening=screening,
                    note=block["note"],
                    consent=ack,
                    by=self.user,
                    client_id=_derived(client_id, "referral"),
                    home_visit=visit,
                )
            except services.CommunityError as exc:
                raise ValidationError({"referral": {exc.field or "detail": [str(exc)]}, "code": exc.code}) from None
        elif severity in (catalogue.SEVERITY_EMERGENCY, catalogue.SEVERITY_URGENT):
            services.open_danger_sign_task(visit)
        return self._visit_result(visit, client_id, created=True)

    def _visit_result(self, visit: HomeVisit, client_id, *, created: bool) -> sync.ItemResult:
        referral = visit.referrals.order_by("sent_at").first()
        screening = visit.screenings.order_by("created_at").first()
        return sync.ItemResult(
            str(client_id),
            sync.CREATED if created else sync.DUPLICATE,
            id=str(visit.pk),
            data={
                "danger_severity": visit.danger_severity,
                "advice": services.FIELD_ADVICE.get(visit.danger_severity),
                "advice_source": services.FIELD_ADVICE_SOURCE,
                "far_from_home": visit.far_from_home,
                "distance_from_home_m": visit.distance_from_home_m,
                "screening": (
                    {
                        "id": str(screening.pk),
                        "level": screening.level or None,
                        "reasons": screening.reasons,
                        "suggested_referral": services.SUGGESTED.get(screening.level),
                    }
                    if screening
                    else None
                ),
                "referral": (
                    {"id": str(referral.pk), "urgency": referral.urgency, "status": referral.status}
                    if referral
                    else None
                ),
            },
        )

    def _referral(self, item: dict, client_id) -> sync.ItemResult:
        from momcare_platform.modules.pregnancy.community.models import CommunityReferral  # noqa: PLC0415

        stored = CommunityReferral.objects.filter(ngo=self.ngo, sent_by=self.user, client_id=client_id).first()
        if stored is None:
            member = self.member_of(item)
            stored, _created = send_from_input(self.ngo, member, item, by=self.user, client_id=client_id)
            created = True
        else:
            created = False
        return sync.ItemResult(
            str(client_id),
            sync.CREATED if created else sync.DUPLICATE,
            id=str(stored.pk),
            data={"urgency": stored.urgency, "status": stored.status},
        )

    def _survey_response(self, item: dict, client_id) -> sync.ItemResult:
        from momcare_platform.modules.pregnancy.outreach import surveys  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.outreach.models import Survey, SurveyResponse  # noqa: PLC0415

        survey_pk = sync.parse_client_id(item.get("survey"))
        survey = Survey.objects.filter(pk=survey_pk, ngo=self.ngo).first() if survey_pk else None
        if survey is None:
            raise ValidationError({"survey": ["Survey not found."]})
        stored = SurveyResponse.objects.filter(survey=survey, client_id=client_id).first()
        if stored is not None:
            return sync.ItemResult(str(client_id), sync.DUPLICATE, id=str(stored.pk))
        member = self.member_of(item)
        try:
            response, created = surveys.submit(
                survey,
                member=member,
                answers=item.get("answers"),
                channel=SurveyResponse.CHANNEL_FIELD_WORKER,
                client_id=client_id,
            )
        except surveys.SurveyError as exc:
            raise ValidationError({exc.field or "detail": [str(exc)], "code": exc.code}) from None
        return sync.ItemResult(str(client_id), sync.CREATED if created else sync.DUPLICATE, id=str(response.pk))

    # ── Phase 22: camps and supplies ────────────────────────────────────────

    def _camp_of(self, item: dict):
        from momcare_platform.modules.pregnancy.outreach.models import HealthCamp  # noqa: PLC0415

        pk = sync.parse_client_id(item.get("camp"))
        camp = HealthCamp.objects.filter(pk=pk, ngo=self.ngo).first() if pk else None
        if camp is None:
            raise ValidationError({"camp": ["Not one of your NGO's camps."]})
        return camp

    def _camp_screening(self, item: dict, client_id) -> sync.ItemResult:
        from momcare_platform.modules.pregnancy.community import camps  # noqa: PLC0415

        stored = ScreeningResult.objects.filter(ngo=self.ngo, worker=self.user, client_id=client_id).first()
        if stored is not None:
            return sync.ItemResult(str(client_id), sync.DUPLICATE, id=str(stored.pk), data=camps.result_data(stored))
        camp = self._camp_of(item)
        named = bool(item.get("member") or item.get("member_client_id"))
        if named == (item.get("walk_in") is True):
            raise ValidationError(
                {"member": ["Name the woman (member or member_client_id), or send walk_in: true -- not both."]}
            )
        member = self.member_of(item) if named else None
        values = _valid(ScreeningValuesSerializer(data=item))
        measured_at = values.pop("measured_at", None)
        if measured_at is None:
            raise ValidationError({"measured_at": ["When she was measured (ISO 8601 with its zone)."]})
        corrects = None
        if item.get("corrects"):
            pk = sync.parse_client_id(item["corrects"])
            corrects = ScreeningResult.objects.filter(pk=pk, ngo=self.ngo, camp=camp).first() if pk else None
            if corrects is None:
                raise ValidationError({"corrects": ["The screening it corrects was not found at this camp."]})
        screening, created = camps.screen(
            camp,
            worker=self.user,
            client_id=client_id,
            measured_at=measured_at,
            values=values,
            member=member,
            corrects=corrects,
        )
        return sync.ItemResult(
            str(client_id),
            sync.CREATED if created else sync.DUPLICATE,
            id=str(screening.pk),
            data=camps.result_data(screening),
        )

    def _distribution(self, item: dict, client_id) -> sync.ItemResult:
        from momcare_platform.modules.pregnancy.supplies import services as supplies  # noqa: PLC0415
        from momcare_platform.modules.pregnancy.supplies.api.serializers import (  # noqa: PLC0415
            DistributionItemSerializer,
        )
        from momcare_platform.modules.pregnancy.supplies.models import StockMovement, SupplyItem  # noqa: PLC0415

        stored = StockMovement.objects.filter(ngo=self.ngo, recorded_by=self.user, client_id=client_id).first()
        if stored is not None:
            return sync.ItemResult(str(client_id), sync.DUPLICATE, id=str(stored.pk), data=_handed(stored))
        body = _valid(DistributionItemSerializer(data=item))
        # A retired item too: the service accepts a distribution that happened before the retirement.
        supply = SupplyItem.objects.filter(pk=body["supply_item"], ngo=self.ngo).first()
        if supply is None:
            raise ValidationError({"supply_item": ["Not one of your NGO's supply items."]})
        member = self.member_of(item) if (item.get("member") or item.get("member_client_id")) else None
        visit = None
        if item.get("visit") or item.get("visit_client_id"):
            lookup = (
                {"pk": sync.parse_client_id(item["visit"])}
                if item.get("visit")
                else {"client_id": sync.parse_client_id(item["visit_client_id"]), "worker": self.user}
            )
            # Only a visit to a woman on this worker's own list, like every other lookup.
            visit = (
                HomeVisit.objects.filter(ngo=self.ngo, member__in=self._members(), **lookup)
                .select_related("member")
                .first()
            )
            if visit is None:
                raise ValidationError({"visit": ["Home visit not found."]})
            member = member or visit.member
        camp = self._camp_of(item) if item.get("camp") else None
        if member is None and camp is None:
            raise ValidationError({"member": ["Name the woman, the home visit or the camp it was handed out at."]})
        try:
            movement, created = supplies.record_movement(
                supply,
                kind=StockMovement.KIND_DISTRIBUTE,
                quantity=body["quantity"],
                by=self.user,
                via=StockMovement.VIA_FIELD_APP,
                occurred_at=body["occurred_at"],
                batch_number=body["batch_number"],
                camp=camp,
                member=member,
                home_visit=visit,
                note=body["note"],
                client_id=client_id,
                # Handed out offline already: kept, never lost (a negative
                # balance shows for a coordinator to reconcile).
                allow_negative=True,
            )
        except supplies.SupplyError as exc:
            raise ValidationError({exc.field or "detail": [str(exc)], "code": exc.code}) from None
        return sync.ItemResult(
            str(client_id), sync.CREATED if created else sync.DUPLICATE, id=str(movement.pk), data=_handed(movement)
        )


def _handed(movement) -> dict:
    from momcare_platform.modules.pregnancy.supplies import services as supplies  # noqa: PLC0415

    item = movement.item
    return {"item": item.name, "quantity": movement.quantity, "unit": item.unit, "on_hand": supplies.on_hand(item)}


def send_from_input(ngo, member: CommunityMember, data: dict, *, by, client_id=None):
    """A referral sent on its own (the portal's POST, or a ``referral`` sync
    item): validated here, sent by ``referrals.send``."""
    body = _valid(ReferralCreateSerializer(data={**data, "member": str(member.pk)}))
    ack = _nested(AcknowledgementSerializer(data=body["consent"]), "consent")
    signs, _severity = services.clean_danger_signs(body["danger_signs"], body["phase"])
    screening = None
    if body.get("screening"):
        screening = ScreeningResult.objects.filter(pk=body["screening"], ngo=ngo, member=member).first()
        if screening is None:
            raise ValidationError({"screening": ["Not one of this woman's screenings."]})
    if member.is_deidentified:
        raise services.CommunityError("Her details were removed; no referral can be sent.", "consent_withdrawn", 409)
    return referrals.send(
        ngo=ngo,
        member=member,
        to_organization_id=body["to_organization"],
        to_location_id=body.get("to_location"),
        urgency=body["urgency"],
        signs=signs,
        screening=screening,
        note=body["note"],
        consent=ack,
        by=by,
        client_id=client_id,
    )


def _now():
    from django.utils import timezone  # noqa: PLC0415

    return timezone.now()


def _datetime(value, field: str):
    from django.utils.dateparse import parse_datetime  # noqa: PLC0415

    try:
        parsed = parse_datetime(str(value)) if value else None
    except ValueError:  # well formed but impossible (2026-02-30): was a 500 for the whole batch
        parsed = None
    if parsed is None:
        raise ValidationError({field: ["A date and time with its zone (ISO 8601) is required."]})
    return parsed
