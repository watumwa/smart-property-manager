import calendar
from datetime import date, timedelta
from decimal import Decimal

import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def populate_rental_periods(apps, schema_editor):
    RentCharge = apps.get_model("rent", "RentCharge")
    for charge in RentCharge.objects.all().iterator():
        period_start = charge.due_date
        year = period_start.year + (period_start.month == 12)
        month = (period_start.month % 12) + 1
        next_due = date(
            year,
            month,
            min(period_start.day, calendar.monthrange(year, month)[1]),
        )
        charge.period_start = period_start
        charge.period_end = next_due - timedelta(days=1)
        charge.save(update_fields=["period_start", "period_end"])


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("rent", "0001_initial"),
        ("tenants", "0003_tenancy_late_fee_policy"),
    ]

    operations = [
        migrations.AddField(
            model_name="rentcharge",
            name="daily_late_fee_snapshot",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("0"),
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="rentcharge",
            name="grace_days_snapshot",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="rentcharge",
            name="late_fee_cap_snapshot",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=14,
                null=True,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="rentcharge",
            name="penalties_enabled_snapshot",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="rentcharge",
            name="period_end",
            field=models.DateField(null=True),
        ),
        migrations.AddField(
            model_name="rentcharge",
            name="period_start",
            field=models.DateField(null=True),
        ),
        migrations.AlterField(
            model_name="rentcharge",
            name="status",
            field=models.CharField(
                choices=[
                    ("UNPAID", "Unpaid"),
                    ("PARTIAL", "Partially paid"),
                    ("PAID", "Paid"),
                    ("OVERDUE", "Overdue"),
                    ("PENALTY_DUE", "Rent paid, penalty due"),
                    ("CREDIT", "Overpaid"),
                ],
                default="UNPAID",
                max_length=20,
            ),
        ),
        migrations.RunPython(populate_rental_periods, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="rentcharge",
            name="period_end",
            field=models.DateField(),
        ),
        migrations.AlterField(
            model_name="rentcharge",
            name="period_start",
            field=models.DateField(),
        ),
        migrations.CreateModel(
            name="LateFeeAssessment",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("assessment_date", models.DateField()),
                (
                    "amount",
                    models.DecimalField(
                        decimal_places=2,
                        max_digits=14,
                        validators=[django.core.validators.MinValueValidator(0.01)],
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("ACTIVE", "Active"),
                            ("WAIVED", "Waived"),
                            ("REVERSED", "Reversed"),
                        ],
                        default="ACTIVE",
                        max_length=20,
                    ),
                ),
                ("assessed_automatically", models.BooleanField(default=True)),
                ("changed_at", models.DateTimeField(blank=True, null=True)),
                ("change_reason", models.CharField(blank=True, max_length=255)),
                (
                    "changed_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="changed_late_fees",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "rent_charge",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="late_fee_assessments",
                        to="rent.rentcharge",
                    ),
                ),
            ],
            options={
                "ordering": ("assessment_date", "id"),
                "constraints": [
                    models.UniqueConstraint(
                        fields=("rent_charge", "assessment_date"),
                        name="unique_daily_late_fee_per_rent_charge",
                    )
                ],
            },
        ),
    ]
