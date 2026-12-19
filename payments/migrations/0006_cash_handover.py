from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("payments", "0005_alter_payment_method_cashsubmission_and_more"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="CashHandover", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("created_at", models.DateTimeField(auto_now_add=True)), ("updated_at", models.DateTimeField(auto_now=True)),
            ("expected", models.DecimalField(max_digits=14, decimal_places=2)), ("declared", models.DecimalField(max_digits=14, decimal_places=2)),
            ("counted", models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)),
            ("received_at", models.DateTimeField(null=True, blank=True)),
            ("note", models.CharField(max_length=255, blank=True)), ("reconciliation_note", models.CharField(max_length=255, blank=True)),
            ("collector", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="cash_handovers", to=settings.AUTH_USER_MODEL)),
            ("received_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="received_cash_handovers", to=settings.AUTH_USER_MODEL, null=True, blank=True)),
        ]),
        migrations.CreateModel(name="CashHandoverItem", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("amount", models.DecimalField(max_digits=14, decimal_places=2)),
            ("handover", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="items", to="payments.cashhandover")),
            ("payment", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="handover_item", to="payments.payment")),
        ]),
        migrations.AddField(model_name="cashhandover", name="payments", field=models.ManyToManyField(related_name="cash_handovers", through="payments.CashHandoverItem", to="payments.payment")),
    ]
