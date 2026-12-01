"""Automatic risk scoring whenever a reading is saved.

Reassessment used to be triggered by hand, called inline inside
``ReadingListCreateView.post()`` — correct today because that view is the
only place a reading is ever created, but a second write path added later
(a bulk import, a different endpoint) could easily forget that call and save
a reading with no risk check at all, silently. This signal closes that
door: any code that creates a ``VitalReading`` gets scored, regardless of
which code that is — the check no longer depends on one view remembering to
run it.

Fires synchronously, inside the same transaction as the save that triggered
it (Django dispatches ``post_save`` in-process, and ``ATOMIC_REQUESTS``
already wraps every request in one transaction) — this changes nothing
about the "scoring and alerting are one transaction" guarantee documented on
``reassess_risk()`` itself.

Does NOT fire for ``bulk_create()`` — Django signals never do, for any
model, by design. A future bulk-reading import must call ``reassess_risk()``
explicitly per pregnancy; this signal only covers the ordinary
``.create()``/``.save()`` path.
"""

from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver

from momcare_platform.core.patients.models import Patient
from momcare_platform.modules.pregnancy.vitals.models import VitalReading
from momcare_platform.modules.pregnancy.vitals.services import reassess_risk


@receiver(post_save, sender=VitalReading)
def score_reading_on_save(sender, instance, created, **kwargs):
    if not created:
        return
    if instance.window_quality == VitalReading.QUALITY_EMPTY:
        # A band window with nothing usable in it (Phase 5) is kept so the
        # upload stays idempotent and the gap is visible, but it is not
        # scored: the only inputs left would be her age and carried-forward
        # labs, a judgement about a moment nobody measured.
        return
    # The reading just saved, not "the latest": a backdated reading gets its
    # own row (Phase 3).
    reassess_risk(instance.pregnancy, instance)


@receiver(post_save, sender=VitalReading, dispatch_uid="analytics_update_last_reading_at")
def update_last_reading_at(sender, instance, created, **kwargs):
    """Feeds ``Patient.last_reading_at`` -- the Unseen Readings / Reading
    Reminder care activities' own source field (see core.analytics). Readings
    are never edited or deleted (see this app's own "not editable" rule), so
    unlike core.analytics.signals this only ever needs the create path: a
    reading's ``recorded_at`` can only move the cached value forward, never
    require reconciling an edit or a delete.
    """
    if not created or instance.window_quality == VitalReading.QUALITY_EMPTY:
        # An empty band window is not a reading anybody could look at.
        return
    patient_id = instance.pregnancy.patient_id
    Patient.objects.filter(pk=patient_id).filter(
        Q(last_reading_at__isnull=True) | Q(last_reading_at__lt=instance.recorded_at),
    ).update(last_reading_at=instance.recorded_at)
