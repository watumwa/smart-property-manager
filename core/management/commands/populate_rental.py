from datetime import datetime, time, timedelta
from decimal import Decimal
from secrets import token_urlsafe

from django.contrib.auth.models import User
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from accounts.models import StaffProfile
from properties.models import Landlord, Property, PropertyAssignment, Unit
from tenants.models import Tenant, Tenancy, PortalAccount
from rent.services import generate_charge_for_tenancy, assess_late_fees
from payments.services import record_cash_payment, verify_and_allocate, import_equity_statement_row, match_transaction


class Command(BaseCommand):
    help = "Populate two completed months of explicitly fictional rental activity."

    def add_arguments(self, parser):
        parser.add_argument("--confirm-fictional", action="store_true")

    def handle(self, *args, **options):
        if not options["confirm_fictional"]:
            raise CommandError("Explicit --confirm-fictional is required.")
        names = ["admin", "manager", "staff", "collector", "collector2", "tenant", "tenant2"]
        credentials = {}
        today = timezone.localdate()
        last = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        first = (last - timedelta(days=1)).replace(day=1)
        marker = "FICTIONAL RENTAL SAMPLE V1"
        with transaction.atomic():
            if Landlord.objects.filter(notes=marker).exists():
                raise CommandError("Sample already exists; refusing duplicate financial entries.")
            if User.objects.filter(username__in=names).exists():
                raise CommandError("One or more requested usernames already exist. No records changed.")
            users = {}
            for name in names:
                password = token_urlsafe(18)
                credentials[name] = password
                users[name] = User.objects.create_user(
                    username=name, password=password,
                    is_staff=name == "admin", is_superuser=name == "admin",
                )
            for name, role in [("manager","MANAGER"),("staff","STAFF"),("collector","COLLECTOR"),("collector2","COLLECTOR")]:
                StaffProfile.objects.create(user=users[name], role=role)
            owner = Landlord.objects.create(full_name="Sample Property Holdings (Fictional)", notes=marker)
            count = receipts = charges = 0
            for j, area in enumerate(["Ntinda", "Kira", "Makindye"]):
                prop = Property.objects.create(landlord=owner, name=f"{area} Sample Residences", address=f"{area}, Uganda", description=marker)
                for name in ["staff", "collector", "collector2"]:
                    PropertyAssignment.objects.create(property=prop, staff=users[name])
                for i in range(1, 13):
                    amount = Decimal(350000 + (i % 5) * 100000 + j * 50000)
                    occupied = i <= 10
                    unit = Unit.objects.create(property=prop, unit_number=f"A{i:02}", monthly_rent=amount, status="OCCUPIED" if occupied else "VACANT", notes=marker)
                    if not occupied:
                        continue
                    count += 1
                    tenant = Tenant.objects.create(full_name=f"Sample Tenant {count:02}", notes=marker)
                    lease = Tenancy.objects.create(tenant=tenant, unit=unit, start_date=first, monthly_rent=amount, due_day=1, grace_days=5, penalties_enabled=True, daily_late_fee=10000, late_fee_cap=100000)
                    if count <= 2:
                        PortalAccount.objects.create(tenancy=lease, user=users["tenant" if count == 1 else "tenant2"], must_change=False)
                    for m, month in enumerate([first,last]):
                        charge, created = generate_charge_for_tenancy(lease, month)
                        charges += int(created)
                        if (count + m) % 7 == 0:
                            continue
                        day = month + timedelta(days=2 if count % 3 else 9)
                        received = timezone.make_aware(datetime.combine(day,time(10)))
                        paid = amount if count % 5 else amount / 2
                        if count % 2:
                            payment = record_cash_payment(lease, paid, received, users["collector" if j % 2 == 0 else "collector2"], source_note=marker)
                        else:
                            bank, _ = import_equity_statement_row({"reference":f"SAMPLE-{count}-{m}", "transaction_date":received.isoformat(), "amount":str(paid), "narrative":marker})
                            payment = match_transaction(bank, lease, user=users["manager"])
                        if count % 11:
                            verify_and_allocate(payment, users["manager"])
                        receipts += 1
                    assess_late_fees(as_of_date=today, tenancy=lease)
        self.stdout.write(self.style.SUCCESS(f"Created 3 properties, 36 units, {count} tenancies, {charges} charges, {receipts} payments. All fictional."))
        for name, password in credentials.items():
            self.stdout.write(f"{name}: {password}")
