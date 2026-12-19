from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("payments", "0008_cash_bank_deposit")]
    operations = [migrations.CreateModel(name="ReceiptSMS", fields=[
        ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
        ("created_at", models.DateTimeField(auto_now_add=True)),
        ("updated_at", models.DateTimeField(auto_now=True)),
        ("phone", models.CharField(max_length=13)),
        ("status", models.CharField(max_length=24, default="QUEUED")),
        ("sid", models.CharField(max_length=64, blank=True)),
        ("payment", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="receipt_sms", to="payments.payment")),
    ])]
