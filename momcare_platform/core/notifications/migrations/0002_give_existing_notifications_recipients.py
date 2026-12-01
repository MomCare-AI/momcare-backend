"""Every pre-Phase-7 notification was one org-wide row that all of a
hospital's staff shared. Each becomes one row per hospital-side staff member
of that hospital (who could all see it before), keeping its read state and
time; the shared original is then removed. A row whose hospital has no such
staff left goes with it -- there is nobody it could be shown to.

Runs with the RLS bypass flag: this is a schema change over every hospital's
rows, not a request (same as geo.0003).
"""

from django.db import migrations

STAFF_ROLES = ("hospital_admin", "provider", "nurse", "care_manager")

TARGET_BY_TYPE = {
    "patient_join_request": "join_request",
    "device_offline": "patient",
    "lab_review_pending": "lab_review",
}


def fan_out(apps, schema_editor):
    schema_editor.execute("SET LOCAL app.rls_bypass = 'on'")
    Notification = apps.get_model("notifications", "Notification")
    User = apps.get_model("users", "User")

    staff_by_org: dict = {}
    copies = []
    shared = list(Notification.objects.filter(recipient__isnull=True))
    for row in shared:
        if row.organization_id not in staff_by_org:
            staff_by_org[row.organization_id] = list(
                User.objects.filter(
                    organization_id=row.organization_id,
                    is_active=True,
                    role__code__in=STAFF_ROLES,
                ).values_list("pk", flat=True)
            )
        for user_id in staff_by_org[row.organization_id]:
            copies.append(
                Notification(
                    organization_id=row.organization_id,
                    recipient_id=user_id,
                    notification_type=row.notification_type,
                    message=row.message,
                    target_kind=TARGET_BY_TYPE.get(row.notification_type, ""),
                    related_object_id=row.related_object_id,
                    is_read=row.is_read,
                    read_at=row.read_at,
                )
            )
    created = Notification.objects.bulk_create(copies, batch_size=500)
    # bulk_create sets created_at to now (auto_now_add); restore each copy's
    # original time so the feed keeps its order.
    originals = {}
    for row in shared:
        originals.setdefault((row.organization_id, row.notification_type, row.related_object_id, row.message), row)
    for copy in created:
        source = originals[(copy.organization_id, copy.notification_type, copy.related_object_id, copy.message)]
        Notification.objects.filter(pk=copy.pk).update(created_at=source.created_at, updated_at=source.updated_at)
    Notification.objects.filter(pk__in=[row.pk for row in shared]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("notifications", "0001_initial"),
        ("users", "0001_initial"),
    ]

    operations = [migrations.RunPython(fan_out, migrations.RunPython.noop)]
