"""Two coordinators booking one driver at once (Phase 22, design N7): the
crew member's row lock means exactly one shift is stored.

No module-level ``django_db`` mark on purpose: the race needs committed rows
that the threads' own connections can see."""

from __future__ import annotations

import threading
from datetime import timedelta

from django.db import connection
from django.utils import timezone

from momcare_platform.modules.pregnancy.emergencies import rota
from momcare_platform.modules.pregnancy.emergencies.models import CrewMember, CrewShift

# The race needs rows two other connections can see, so they are committed --
# not with ``transaction=True``, which would flush the shared test database and
# take the migration-seeded rows with it (the Phase 10B race test's note): the
# test commits its own NGO and crew member and deletes exactly those after.


def test_two_bookings_at_once_cannot_both_win(django_db_setup, django_db_blocker):
    """The crew member's row lock serialises two coordinators booking the same
    driver for the same hours: exactly one shift is stored."""
    from momcare_platform.core.ngo.models import Ngo  # noqa: PLC0415

    with django_db_blocker.unblock():
        ngo = Ngo.objects.create(
            name="Rota Race NGO",
            email="rota-race@ngo.test",
            phone="0421234567",
            address="1 Race Road",
            registration_authority="Other",
            registration_type="Other",
            registration_number="ROTA-RACE-1",
            registration_date=timezone.now().date(),
            rep_name="Race Rep",
            rep_national_id="35202-1234567-1",
            rep_designation="Director",
            rep_email="rota-race-rep@ngo.test",
            rep_phone="03001234567",
            status=Ngo.STATUS_VERIFIED,
            band_code="RTRACE",
        )
        driver = CrewMember.objects.create(ngo=ngo, name="Race Driver", phone="03001234567")
        start = timezone.now() + timedelta(days=2)
        results: list = []
        barrier = threading.Barrier(2)

        def book():
            try:
                barrier.wait(timeout=10)
                rota.create_shift(
                    ngo.pk, crew_member=driver, ambulance=None, starts_at=start, ends_at=start + timedelta(hours=6)
                )
                results.append("ok")
            except rota.RotaError as exc:
                results.append(exc.code)
            except Exception as exc:  # noqa: BLE001 - shown in the assertion, not lost in the thread
                results.append(repr(exc))
            finally:
                connection.close()

        try:
            threads = [threading.Thread(target=book) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
            assert sorted(results) == ["ok", "shift_overlap"]
            assert CrewShift.objects.filter(crew_member=driver, status="scheduled").count() == 1
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM emergencies_crewshift WHERE crew_member_id = %s", [driver.pk])
                cursor.execute("DELETE FROM emergencies_crewmember WHERE id = %s", [driver.pk])
                cursor.execute("DELETE FROM ngo_ngo WHERE id = %s", [ngo.pk])
            connection.close()
