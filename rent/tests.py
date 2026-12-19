from datetime import date
from decimal import Decimal

from django.test import TestCase

from properties.models import Landlord, Property, Unit
from rent.models import RentCharge
from rent.services import assess_late_fees, generate_monthly_charges
from tenants.forms import TenancyForm
from tenants.models import Tenant, Tenancy


class AnniversaryBillingTests(TestCase):
    def setUp(self):
        landlord = Landlord.objects.create(full_name="Test Landlord")
        property_record = Property.objects.create(
            landlord=landlord,
            name="Anchor Court",
            address="Kampala",
        )
        unit = Unit.objects.create(
            property=property_record,
            unit_number="A1",
            monthly_rent=Decimal("500000.00"),
        )
        tenant = Tenant.objects.create(full_name="Month End Tenant")
        self.tenancy = Tenancy.objects.create(
            tenant=tenant,
            unit=unit,
            start_date=date(2027, 1, 31),
            monthly_rent=Decimal("500000.00"),
            due_day=31,
            grace_days=3,
            penalties_enabled=True,
            daily_late_fee=Decimal("10000.00"),
            status="ACTIVE",
        )

    def test_month_end_anniversary_clamps_and_returns_to_anchor_day(self):
        january = generate_monthly_charges(date(2027, 1, 1))[0]
        february = generate_monthly_charges(date(2027, 2, 1))[0]
        march = generate_monthly_charges(date(2027, 3, 1))[0]

        self.assertEqual(january.due_date, date(2027, 1, 31))
        self.assertEqual(february.due_date, date(2027, 2, 28))
        self.assertEqual(march.due_date, date(2027, 3, 31))
        self.assertEqual(january.period_end, date(2027, 2, 27))
        self.assertEqual(february.period_end, date(2027, 3, 30))

    def test_charge_snapshots_policy_and_generation_is_idempotent(self):
        first = generate_monthly_charges(date(2027, 1, 1))
        second = generate_monthly_charges(date(2027, 1, 1))

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        charge = RentCharge.objects.get()
        self.assertEqual(charge.grace_days_snapshot, 3)
        self.assertEqual(charge.daily_late_fee_snapshot, Decimal("10000.00"))

    def test_blank_billing_day_uses_move_in_day(self):
        second_tenant = Tenant.objects.create(full_name="Form Tenant")
        form = TenancyForm(
            data={
                "tenant": second_tenant.pk,
                "unit": self.tenancy.unit_id,
                "start_date": "2027-03-30",
                "monthly_rent": "500000",
                "deposit_amount": "0",
                "due_day": "",
                "grace_days": "2",
                "daily_late_fee": "0",
                "status": "PENDING",
            }
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().due_day, 30)


class LateFeeAssessmentTests(TestCase):
    def setUp(self):
        landlord = Landlord.objects.create(full_name="Test Landlord")
        property_record = Property.objects.create(
            landlord=landlord,
            name="Grace Court",
            address="Kampala",
        )
        unit = Unit.objects.create(
            property=property_record,
            unit_number="B1",
            monthly_rent=Decimal("500000.00"),
        )
        tenant = Tenant.objects.create(full_name="Late Tenant")
        tenancy = Tenancy.objects.create(
            tenant=tenant,
            unit=unit,
            start_date=date(2027, 2, 12),
            monthly_rent=Decimal("500000.00"),
            due_day=12,
            grace_days=3,
            penalties_enabled=True,
            daily_late_fee=Decimal("10000.00"),
            late_fee_cap=Decimal("25000.00"),
            status="ACTIVE",
        )
        self.charge = generate_monthly_charges(date(2027, 2, 1))[0]

    def test_penalty_starts_after_full_grace_period_and_is_idempotent(self):
        first = assess_late_fees(date(2027, 2, 17))
        second = assess_late_fees(date(2027, 2, 17))

        self.assertEqual(
            [fee.assessment_date for fee in first],
            [date(2027, 2, 16), date(2027, 2, 17)],
        )
        self.assertEqual(second, [])
        self.assertEqual(self.charge.late_fee_total, Decimal("20000.00"))

    def test_penalty_cap_can_create_a_smaller_final_daily_fee(self):
        fees = assess_late_fees(date(2027, 2, 20))

        self.assertEqual(
            [fee.amount for fee in fees],
            [Decimal("10000.00"), Decimal("10000.00"), Decimal("5000.00")],
        )
        self.assertEqual(self.charge.late_fee_total, Decimal("25000.00"))
