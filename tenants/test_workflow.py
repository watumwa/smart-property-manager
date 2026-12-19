from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from accounts.models import StaffProfile
from payments.models import PaymentAllocation
from payments.services import record_cash_payment, verify_and_allocate
from properties.models import Landlord, Property, PropertyAssignment, Unit
from rent.periods import recover
from rent.services import assess_late_fees

from .models import Tenancy, Tenant
from .workflow import adjust, held


class RentalTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user("manager")
        StaffProfile.objects.create(user=self.manager, role="MANAGER")
        self.client.force_login(self.manager)
        self.prop = Property.objects.create(
            name="Lake View", landlord=Landlord.objects.create(full_name="Test")
        )
        self.unit = Unit.objects.create(
            property=self.prop, unit_number="R3", monthly_rent=500000
        )
        self.data = dict(
            full_name="Tenant Example",
            unit=self.unit.pk,
            start_date=timezone.localdate(),
            monthly_rent="500000",
            billing_mode="ADVANCE",
            deposit_amount=200000,
            grace_days=5,
            penalties_enabled="on",
            daily_late_fee=10000,
            confirm="on",
        )

    def register(self, **values):
        response = self.client.post("/tenants/new/", self.data | values)
        if response.status_code != 302:
            self.fail(response.context["form"].errors)
        self.assertEqual(self.client.get(response.url).status_code, 200)
        return Tenancy.objects.get()

    def test_move_in_to_exit(self):
        lease = self.register(
            initial_cash=500000, deposit_cash=200000, deposit_ref="D1"
        )
        self.assertEqual(held(lease), 200000)
        charge = lease.rent_charges.get()
        self.assertEqual(charge.balance, 500000)
        verify_and_allocate(lease.payments.get(), self.manager)
        self.assertEqual(charge.balance, 0)
        with self.assertRaises(ValueError):
            adjust(self.manager, lease.pk, dict(action="EXIT", reason="Closing"))
        adjust(
            self.manager,
            lease.pk,
            dict(action="REFUND", amount=200000, reference="D2", reason="Returned"),
        )
        adjust(self.manager, lease.pk, dict(action="EXIT", reason="Closed"))
        self.unit.refresh_from_db()
        self.assertEqual(self.unit.status, "VACANT")
        self.assertEqual(recover(timezone.localdate() + timedelta(days=90)), [])

    def test_atomic_activation(self):
        self.client.post(
            "/tenants/new/", self.data | dict(deposit_cash=300000, deposit_ref="D3")
        )
        self.assertFalse(Tenant.objects.exists())
        lease = self.register()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Tenancy.objects.create(unit=self.unit, tenant=lease.tenant, monthly_rent=50)
        self.assertEqual(Tenancy.objects.count(), 1)

    @patch("django.utils.timezone.localdate", return_value=date(2027, 1, 31))
    def test_arrears_preview_and_recovery(self, _):
        lease = self.register(billing_mode="ARREARS", start_date="2027-01-31")
        self.assertEqual(lease.rent_charges.get().due_date, date(2027, 2, 28))
        adjust(
            self.manager,
            lease.pk,
            dict(action="RATE", month="2027-03", amount="600000", reason="New rate"),
        )
        today = date(2027, 3, 31)
        preview = recover(today, preview=True)
        self.assertEqual(lease.rent_charges.count(), 1)
        self.assertEqual(preview, recover(today))
        self.assertEqual([row[3] for row in preview], [500000, 600000])
        self.assertEqual(recover(today), [])
        self.assertEqual(lease.rent_charges.last().due_date, date(2027, 4, 30))

    @patch("django.utils.timezone.localdate", return_value=date(2027, 1, 25))
    def test_penalty_and_waiver(self, _):
        lease = self.register(start_date="2027-01-15")
        bill = lease.rent_charges.get()
        fees = assess_late_fees()
        self.assertEqual(bill.total_balance, 550000)
        adjust(
            self.manager,
            lease.pk,
            dict(action="WAIVE", target=fees[0].pk, reason="Approved"),
        )
        self.assertEqual(assess_late_fees(), [])
        self.assertEqual(bill.total_balance, 540000)

    def test_reversal_preserves_history(self):
        lease = self.register(initial_cash=500000)
        payment = verify_and_allocate(lease.payments.get(), self.manager)
        adjust(
            self.manager,
            lease.pk,
            dict(action="REVERSE", target=payment.pk, reason="Wrong account"),
        )
        self.assertEqual(lease.rent_charges.get().balance, 500000)
        self.assertEqual(PaymentAllocation.history.count(), 1)
        self.assertFalse(PaymentAllocation.objects.exists())

    def test_backdated_cash_reallocates(self):
        lease = self.register(initial_cash=500000)
        verify_and_allocate(lease.payments.get(), self.manager)
        early = record_cash_payment(
            lease, "300000", timezone.now() - timedelta(hours=1), self.manager
        )
        verify_and_allocate(early, self.manager)
        self.assertEqual(early.allocated_amount, 300000)
        self.assertEqual(
            lease.payments.exclude(pk=early.pk).get().unallocated_amount, 300000
        )

    def test_scoped_pages(self):
        lease = self.register()
        for url in [
            "/tenants/new/",
            "/tenants/tenancies/new/",
            "/collections/",
            "/calendar/",
            "/arrears/",
            "/payments/",
        ]:
            self.assertEqual(self.client.get(url).status_code, 200)
        user = User.objects.create_user("clerk", is_staff=True)
        StaffProfile.objects.create(user=user)
        self.client.force_login(user)
        self.assertNotContains(self.client.get("/collections/"), "Tenant Example")
        PropertyAssignment.objects.create(property=self.prop, staff=user)
        self.assertContains(self.client.get("/collections/"), "Tenant Example")
        self.assertEqual(
            self.client.post(
                f"/tenants/tenancies/{lease.pk}/change/",
                dict(action="EXIT", reason="No"),
            ).status_code,
            403,
        )

    def test_existing_tenant_fixed_day(self):
        tenant = Tenant.objects.create(full_name="Existing")
        day = 2 if timezone.localdate().day == 1 else 1
        response = self.client.post(
            "/tenants/tenancies/new/",
            self.data | dict(tenant=tenant.pk, due_day=day, first_amount=125000),
        )
        self.assertEqual(response.status_code, 302)
        bill = tenant.tenancies.get().rent_charges.get()
        self.assertEqual(bill.amount, 125000)
        self.assertEqual(bill.period_start, timezone.localdate())
        self.assertEqual((bill.period_end + timedelta(days=1)).day, day)

    def test_legacy_cutover_only_recovers_confirmed_months(self):
        lease = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name="Legacy"),
            unit=self.unit,
            start_date=date(2025, 1, 1),
            monthly_rent=500000,
        )
        self.assertEqual(len(recover(date(2025, 5, 1), preview=True)), 1)
        adjust(
            self.manager,
            lease.pk,
            dict(action="CUTOVER", month="2025-04", reason="Confirmed April onward"),
        )
        self.assertEqual(len(recover(date(2025, 5, 1))), 2)

    def test_duplicate_deposit_reference_rolls_back(self):
        lease = self.register(deposit_cash=50000, deposit_ref="A1")
        with self.assertRaises(IntegrityError):
            adjust(
                self.manager,
                lease.pk,
                dict(action="RECEIPT", reference="A1", amount=10000, reason="Retry"),
            )
        self.assertEqual(held(lease), 50000)
