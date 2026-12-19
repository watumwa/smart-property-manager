from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("payments", "0006_cash_handover"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(name="CashDiscrepancyResolution", fields=[
        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
        ("created_at", models.DateTimeField(auto_now_add=True)),
        ("updated_at", models.DateTimeField(auto_now=True)),
        ("outcome", models.CharField(max_length=20, choices=[("RECOVERED","Recovered"),("WRITE_OFF","Authorized write-off"),("EXCESS","Excess accounted for")])),
        ("note", models.CharField(max_length=255)),
        ("handover", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="resolution", to="payments.cashhandover")),
        ("resolved_by", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
    ])]
