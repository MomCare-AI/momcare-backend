"""Phase 7: ``Notification`` moves to the new ``notifications`` app.

State only. The table (``organization_notification``), its rows and its RLS
policy (0022) stay exactly where they are; ``notifications.0001`` picks the
same table up under the new app with ``db_table`` pointing at it.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0039_notification_lab_review_pending"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.DeleteModel(name="Notification")],
            database_operations=[],
        ),
    ]
