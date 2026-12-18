from django.db import migrations, models


def populate_payment_references(apps, schema_editor):
    Tenancy = apps.get_model("tenants", "Tenancy")
    for tenancy in Tenancy.objects.filter(payment_reference__isnull=True).iterator():
        tenancy.payment_reference = f"SPM-{tenancy.pk:06d}"
        tenancy.save(update_fields=["payment_reference"])


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenancy",
            name="payment_reference",
            field=models.CharField(
                blank=True,
                editable=False,
                help_text="Stable reference tenants include with rent payments.",
                max_length=32,
                null=True,
                unique=True,
            ),
        ),
        migrations.RunPython(
            populate_payment_references,
            migrations.RunPython.noop,
        ),
    ]
