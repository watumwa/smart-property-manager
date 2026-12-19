from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("payments", "0007_cash_discrepancy_resolution"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(name="CashBankDeposit", fields=[
        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
        ("created_at", models.DateTimeField(auto_now_add=True)),
        ("updated_at", models.DateTimeField(auto_now=True)),
        ("reference", models.CharField(max_length=120, unique=True)),
        ("amount", models.DecimalField(max_digits=14, decimal_places=2)),
        ("verified_at", models.DateTimeField(null=True, blank=True)),
        ("handover", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="deposit", to="payments.cashhandover")),
        ("bank_transaction", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, null=True, blank=True, to="payments.banktransaction")),
        ("submitted_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="submitted_cash_deposits", to=settings.AUTH_USER_MODEL)),
        ("verified_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, null=True, blank=True, related_name="verified_cash_deposits", to=settings.AUTH_USER_MODEL)),
    ])]
