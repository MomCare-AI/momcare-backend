# Review batch 39: an issued invoice keeps the name it was issued to.

from django.db import migrations, models
from django.db.models import OuterRef, Subquery


def backfill(apps, schema_editor):
    """Invoices issued before this field get the hospital's current name: the
    best record there is of the name they were issued under."""
    invoice = apps.get_model("billing", "Invoice")
    organization = apps.get_model("organization", "Organization")
    invoice.objects.exclude(status="draft").filter(billed_to_name="").update(
        billed_to_name=Subquery(organization.objects.filter(pk=OuterRef("organization_id")).values("name")[:1])
    )


class Migration(migrations.Migration):
    dependencies = [
        ("billing", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="billed_to_name",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
