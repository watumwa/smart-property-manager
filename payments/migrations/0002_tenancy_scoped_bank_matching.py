import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


def populate_payment_tenancies(apps, schema_editor):
    Payment = apps.get_model("payments", "Payment")
    Tenancy = apps.get_model("tenants", "Tenancy")

    for payment in Payment.objects.all().iterator():
        allocation_tenancy_ids = set(
            payment.allocations.values_list(
                "rent_charge__tenancy_id",
                flat=True,
            )
        )
        if len(allocation_tenancy_ids) == 1:
            tenancy_id = allocation_tenancy_ids.pop()
        else:
            tenant_tenancy_ids = list(
                Tenancy.objects.filter(tenant_id=payment.tenant_id).values_list(
                    "id",
                    flat=True,
                )
            )
            if len(tenant_tenancy_ids) != 1:
                raise RuntimeError(
                    "Payment tenancy backfill is ambiguous for payment "
                    f"{payment.pk}. Resolve the tenant's tenancy before migrating."
                )
            tenancy_id = tenant_tenancy_ids[0]

        payment.tenancy_id = tenancy_id
        payment.save(update_fields=["tenancy"])


class Migration(migrations.Migration):
    dependencies = [
        ("payments", "0001_initial"),
        ("tenants", "0002_tenancy_payment_reference"),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="tenancy",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="payments",
                to="tenants.tenancy",
            ),
        ),
        migrations.RunPython(
            populate_payment_tenancies,
            migrations.RunPython.noop,
        ),
        migrations.AlterField(
            model_name="payment",
            name="tenancy",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="payments",
                to="tenants.tenancy",
            ),
        ),
        migrations.RemoveField(
            model_name="payment",
            name="tenant",
        ),
        migrations.AlterField(
            model_name="banktransaction",
            name="amount",
            field=models.DecimalField(
                decimal_places=2,
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(0.01)],
            ),
        ),
        migrations.AlterField(
            model_name="banktransaction",
            name="matched_payment",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="bank_transaction",
                to="payments.payment",
            ),
        ),
        migrations.AlterField(
            model_name="banktransaction",
            name="reconciliation_status",
            field=models.CharField(
                choices=[
                    ("UNMATCHED", "Unmatched"),
                    ("MATCHED", "Matched, awaiting verification"),
                    ("RECONCILED", "Reconciled"),
                ],
                default="UNMATCHED",
                max_length=20,
            ),
        ),
    ]
