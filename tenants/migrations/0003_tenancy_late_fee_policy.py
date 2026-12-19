from decimal import Decimal

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0002_tenancy_payment_reference"),
    ]

    operations = [
        migrations.AlterField(
            model_name="tenancy",
            name="due_day",
            field=models.PositiveSmallIntegerField(
                blank=True,
                default=5,
                help_text="Monthly billing day. Leave blank to use the move-in day.",
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(31),
                ],
            ),
        ),
        migrations.AddField(
            model_name="tenancy",
            name="daily_late_fee",
            field=models.DecimalField(
                decimal_places=2,
                default=Decimal("0"),
                max_digits=14,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="tenancy",
            name="grace_days",
            field=models.PositiveSmallIntegerField(
                default=0,
                help_text="Number of full days after the due date before penalties start.",
                validators=[django.core.validators.MaxValueValidator(31)],
            ),
        ),
        migrations.AddField(
            model_name="tenancy",
            name="late_fee_cap",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text="Optional maximum late fees for one monthly rent charge.",
                max_digits=14,
                null=True,
                validators=[django.core.validators.MinValueValidator(0)],
            ),
        ),
        migrations.AddField(
            model_name="tenancy",
            name="penalties_enabled",
            field=models.BooleanField(default=False),
        ),
    ]
