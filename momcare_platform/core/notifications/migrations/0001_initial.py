"""Phase 7: the notification model, generalised; preferences; the email outbox.

The first operation adopts the existing ``organization_notification`` table
into this app's state without touching the database (its counterpart is
``organization.0040``). Everything after it is an ordinary schema change.
"""

import uuid

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models

TYPE_CHOICES = [
    ("patient_join_request", "Patient join request"),
    ("alert_raised", "Alert raised"),
    ("alert_worsened", "Alert worsened"),
    ("alert_escalated", "Alert escalated"),
    ("lab_review_pending", "Lab report to review"),
    ("lab_review_verified", "Lab report checked"),
    ("lab_review_rejected", "Lab report not accepted"),
    ("document_extraction_ready", "Document read"),
    ("device_low_battery", "Band battery low"),
    ("device_offline", "Band sent no data"),
    ("care_plan_ready", "Care plan ready"),
    ("appointment_reminder", "Appointment reminder"),
    ("medication_reminder", "Medication reminder"),
]

TARGET_CHOICES = [
    ("alert", "Alert"),
    ("join_request", "Join request"),
    ("lab_review", "Lab review"),
    ("document_extraction", "Document extraction"),
    ("device", "Band"),
    ("patient", "Patient"),
    ("care_plan", "Care plan"),
    ("appointment", "Appointment"),
    ("medication", "Medication"),
]


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("organization", "0040_move_notification_to_notifications_app"),
        ("patients", "0027_emergency_contact"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            state_operations=[
                migrations.CreateModel(
                    name="Notification",
                    fields=[
                        (
                            "id",
                            models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False),
                        ),
                        ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                        ("updated_at", models.DateTimeField(auto_now=True)),
                        (
                            "notification_type",
                            models.CharField(
                                choices=[
                                    ("patient_join_request", "Patient join request"),
                                    ("device_offline", "Band sent no data"),
                                    ("lab_review_pending", "Lab report to review"),
                                ],
                                db_index=True,
                                max_length=50,
                            ),
                        ),
                        ("message", models.CharField(max_length=255)),
                        ("related_object_id", models.UUIDField(blank=True, null=True)),
                        ("is_read", models.BooleanField(db_index=True, default=False)),
                        ("read_at", models.DateTimeField(blank=True, null=True)),
                        (
                            "organization",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                related_name="notifications",
                                to="organization.organization",
                            ),
                        ),
                    ],
                    options={
                        "db_table": "organization_notification",
                        "ordering": ["-created_at"],
                        "indexes": [
                            models.Index(
                                fields=["organization", "is_read", "-created_at"],
                                name="organizatio_organiz_f6910f_idx",
                            )
                        ],
                    },
                ),
            ],
        ),
        # Per person from now on. Nullable for one migration: 0002 gives every
        # existing org-wide row its recipients, 0003 makes it required.
        migrations.AddField(
            model_name="notification",
            name="recipient",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="notifications",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="notification",
            name="target_kind",
            field=models.CharField(blank=True, choices=TARGET_CHOICES, max_length=30),
        ),
        migrations.AlterField(
            model_name="notification",
            name="organization",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="notifications",
                to="organization.organization",
            ),
        ),
        migrations.AlterField(
            model_name="notification",
            name="notification_type",
            field=models.CharField(choices=TYPE_CHOICES, db_index=True, max_length=50),
        ),
        migrations.AddIndex(
            model_name="notification",
            index=models.Index(fields=["recipient", "is_read", "-created_at"], name="notif_recipient_unread_idx"),
        ),
        migrations.CreateModel(
            name="NotificationPreference",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("email_non_critical", models.BooleanField(default=True)),
                (
                    "user",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="notification_preference",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"abstract": False},
        ),
        migrations.CreateModel(
            name="EmailOutbox",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("target_kind", models.CharField(db_index=True, max_length=30)),
                ("target_id", models.UUIDField(db_index=True)),
                (
                    "audience",
                    models.CharField(choices=[("staff", "Staff"), ("family", "Family contact")], max_length=10),
                ),
                ("reason", models.CharField(blank=True, max_length=30)),
                ("critical", models.BooleanField(default=True)),
                ("recipient_label", models.CharField(blank=True, max_length=160)),
                ("to_email", models.EmailField(blank=True, max_length=254)),
                ("delivered_to", models.EmailField(blank=True, max_length=254)),
                ("dedupe_key", models.CharField(db_index=True, max_length=200)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("queued", "Queued"),
                            ("sent", "Sent"),
                            ("failed", "Failed"),
                            ("skipped_cooldown", "Not sent: already emailed about this alert"),
                            ("skipped_disabled", "Not sent: alert emails are switched off"),
                            ("skipped_no_consent", "Not sent: no consent for family alerts"),
                            ("skipped_muted", "Not sent: muted by the recipient"),
                            ("skipped_no_address", "Not sent: no email address"),
                        ],
                        db_index=True,
                        max_length=30,
                    ),
                ),
                ("detail", models.CharField(blank=True, max_length=255)),
                ("subject", models.CharField(blank=True, max_length=200)),
                ("body", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("sent_at", models.DateTimeField(blank=True, null=True)),
                ("presence_confirmed_at", models.DateTimeField(blank=True, null=True)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="email_outbox",
                        to="organization.organization",
                    ),
                ),
                (
                    "recipient_contact",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="emails",
                        to="patients.emergencycontact",
                    ),
                ),
                (
                    "recipient_user",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "ordering": ["created_at"],
                "indexes": [models.Index(fields=["target_kind", "target_id", "created_at"], name="outbox_target_idx")],
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("status__in", ("queued", "sent"))),
                        fields=("dedupe_key",),
                        name="one_live_email_per_dedupe_key",
                    )
                ],
            },
        ),
    ]
