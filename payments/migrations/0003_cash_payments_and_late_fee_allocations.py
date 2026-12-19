import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("payments", "0002_tenancy_scoped_bank_matching"),
        ("rent", "0002_anniversary_periods_and_late_fees"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="paymentallocation",
            name="unique_payment_charge_allocation",
        ),
        migrations.AlterField(
            model_name="payment",
            name="bank_reference",
            field=models.CharField(
                blank=True,
                max_length=120,
                null=True,
                unique=True,
            ),
        ),
        migrations.AlterField(
            model_name="payment",
            name="method",
            field=models.CharField(
                choices=[
                    ("CASH", "Cash"),
                    ("BANK_TRANSFER", "Bank transfer"),
                    ("MANUAL_BANK", "Manual bank reconciliation"),
                ],
                default="BANK_TRANSFER",
                max_length=30,
            ),
        ),
        migrations.AlterField(
            model_name="payment",
            name="verified_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="verified_payments",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddField(
            model_name="payment",
            name="payer_name",
            field=models.CharField(blank=True, max_length=160),
        ),
        migrations.AddField(
            model_name="payment",
            name="receipt_number",
            field=models.CharField(
                blank=True,
                max_length=40,
                null=True,
                unique=True,
            ),
        ),
        migrations.AddField(
            model_name="payment",
            name="recorded_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="recorded_payments",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="paymentallocation",
            name="rent_charge",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="allocations",
                to="rent.rentcharge",
            ),
        ),
        migrations.AddField(
            model_name="paymentallocation",
            name="late_fee",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="allocations",
                to="rent.latefeeassessment",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentallocation",
            constraint=models.CheckConstraint(
                condition=(
                    Q(("late_fee__isnull", True), ("rent_charge__isnull", False))
                    | Q(("late_fee__isnull", False), ("rent_charge__isnull", True))
                ),
                name="allocation_has_exactly_one_target",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentallocation",
            constraint=models.UniqueConstraint(
                condition=Q(("rent_charge__isnull", False)),
                fields=("payment", "rent_charge"),
                name="unique_payment_rent_allocation",
            ),
        ),
        migrations.AddConstraint(
            model_name="paymentallocation",
            constraint=models.UniqueConstraint(
                condition=Q(("late_fee__isnull", False)),
                fields=("payment", "late_fee"),
                name="unique_payment_late_fee_allocation",
            ),
        ),
    ]
