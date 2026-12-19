from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from payments.models import Payment, PaymentAllocation
from properties.models import Landlord, Property, PropertyAssignment, Unit
from rent.models import LateFeeAssessment, ManagementFee, RentCharge
from rent.services import next_month_date
from tenants.models import Tenancy, Tenant

from .accounts import accounts
from .models import AuditLog, Expense, LandlordPayout


class OwnerTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="requester", is_superuser=True)
        self.second = User.objects.create(username="checker", is_superuser=True)
        self.client.force_login(self.user)
        self.today = timezone.localdate()
        self.month = self.today.replace(day=1)
        self.site = Property.objects.create(
            name="Maple", landlord=Landlord.objects.create(full_name="Owner")
        )
        self.url = f"/landlords/{self.site.pk}/"
        self.lease = Tenancy.objects.create(
            unit=Unit.objects.create(
                property=self.site, unit_number="A", monthly_rent=500000
            ),
            tenant=Tenant.objects.create(full_name="Resident"),
            monthly_rent=500000,
            start_date=self.month,
        )
        self.bill = RentCharge.objects.create(
            tenancy=self.lease,
            billing_month=self.month,
            due_date=self.today,
            amount=500000,
        )
        fee = LateFeeAssessment.objects.create(
            rent_charge=self.bill, assessment_date=self.today, amount=10000
        )
        self.payment = Payment.objects.create(
            tenancy=self.lease,
            payment_date=timezone.now(),
            status="VERIFIED",
            method="CASH",
            amount=600000,
        )
        self.rent = PaymentAllocation.objects.create(
            payment=self.payment, rent_charge=self.bill, allocated_amount=500000
        )
        PaymentAllocation.objects.create(
            payment=self.payment, late_fee=fee, allocated_amount=10000
        )
        Expense.objects.create(
            property=self.site, amount=25000, status="PAID", incurred_on=self.today
        )
        Expense.objects.create(
            property=self.site, amount=2000, status="PENDING", incurred_on=self.today
        )

    def post(self, action, **data):
        return self.client.post(
            self.url, dict(action=action, owner=self.site.landlord_id, **data)
        )

    def setup_account(self):
        self.post(
            "terms",
            effective_month=self.month.strftime("%Y-%m"),
            percent="7.50",
            direct_methods=["BANK_TRANSFER", "MANUAL_BANK"],
            opening_balance=-10000,
            agreement="Signed terms",
            confirmed="on",
        )
        self.assertEqual(self.site.commission_terms.count(), 1)

    def balance(self):
        return accounts([self.site])[self.site.pk].available

    def request_payout(self, amount=400000):
        self.post("request", amount=amount, submission=uuid4())
        return LandlordPayout.objects.filter(status="PENDING").first()

    def test_account(self):
        self.assertContains(self.client.get("/landlords/"), "Set up")
        self.assertContains(self.client.get(self.url), "Set up this account")
        self.setup_account()
        self.assertEqual(self.balance(), 437500)
        self.assertContains(self.client.get(self.url), "37,500")
        self.assertContains(self.client.get("/reports/?report=balances"), "437,500")
        self.assertContains(self.client.get("/reports/?report=commissions"), "37,500")
        self.rent.retired_at = timezone.now()
        self.rent.save()
        self.assertEqual(self.balance(), -25000)

    def test_lifecycle(self):
        self.setup_account()
        self.assertIsNone(self.request_payout(437501))
        row = self.request_payout()
        self.assertEqual(self.balance(), 37500)
        self.request_payout(100)
        self.assertEqual(LandlordPayout.objects.count(), 1)
        self.assertEqual(self.post("approve", payout=row.pk).status_code, 403)
        self.assertEqual(
            self.post("pay", payout=row.pk, reference="abc").status_code, 403
        )
        self.client.force_login(self.second)
        self.assertContains(self.client.get("/inbox/"), "Review payout")
        self.post("approve", payout=row.pk)
        self.assertContains(self.client.get(self.url), "Record payment")
        self.post("pay", payout=row.pk, reference=" ")
        self.assertFalse(LandlordPayout.objects.filter(status="PAID").exists())
        self.post("pay", payout=row.pk, reference=" abc ")
        row.refresh_from_db()
        self.assertEqual(row.reference, "ABC")
        self.assertEqual(row.status, "PAID")
        self.assertEqual(self.balance(), 37500)
        self.assertContains(self.client.get("/reports/?report=payouts"), "ABC")
        self.assertTrue(AuditLog.objects.filter(action="PAYOUT_PAID").exists())
        other = self.request_payout(20000)
        self.client.force_login(self.user)
        self.post("approve", payout=other.pk)
        self.post("pay", payout=other.pk, reference="aBc")
        other.refresh_from_db()
        self.assertEqual(other.status, "APPROVED")

    def test_shortfall_and_release(self):
        self.setup_account()
        row = self.request_payout()
        self.client.force_login(self.second)
        self.post("approve", payout=row.pk)
        self.payment.status = "REVERSED"
        self.payment.save()
        self.post("pay", payout=row.pk, reference="unpaid")
        row.refresh_from_db()
        self.assertEqual(row.status, "APPROVED")
        self.client.force_login(self.user)
        self.post("cancel", payout=row.pk, reason="Funds changed")
        self.assertEqual(self.balance(), -35000)
        self.assertEqual(LandlordPayout.objects.get().status, "CANCELLED")

    def test_terms(self):
        self.setup_account()
        change = dict(
            prior=self.site.commission_terms.get().pk,
            percent=10,
            agreement="New rate",
            confirmed="on",
        )
        self.post("terms", effective_month=self.month.strftime("%Y-%m"), **change)
        self.assertEqual(self.site.commission_terms.count(), 1)
        future = next_month_date(self.month, 1)
        self.post("terms", effective_month=future.strftime("%Y-%m"), **change)
        self.assertEqual(self.site.commission_terms.count(), 2)
        self.assertEqual(self.balance(), 437500)
        self.assertEqual(
            accounts([self.site], future)[self.site.pk].month(future).rate,
            Decimal("10.00"),
        )

    def test_access_and_legacy(self):
        ManagementFee.objects.create(
            property=self.site,
            billing_month=self.month,
            due_date=self.today,
            amount=500,
        )
        self.post(
            "terms",
            effective_month=self.month.strftime("%Y-%m"),
            percent=10,
            opening_balance=0,
            agreement="signed",
            confirmed="on",
        )
        self.assertFalse(self.site.commission_terms.exists())
        staff = User.objects.create(username="caretaker")
        PropertyAssignment.objects.create(staff=staff, property=self.site)
        self.client.force_login(staff)
        self.assertEqual(self.client.get("/landlords/").status_code, 403)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(
            self.post("request", amount=1, submission=uuid4()).status_code, 403
        )

    def test_cutover(self):
        self.setup_account()
        self.payment.payment_date = timezone.localtime().replace(day=1) - timedelta(
            days=1
        )
        self.payment.save()
        self.assertEqual(self.balance(), -35000)

    def test_direct_bank_and_credit(self):
        self.setup_account()
        self.payment.method = "BANK_TRANSFER"
        self.payment.save()
        account = accounts([self.site])[self.site.pk]
        self.assertEqual(account.total("direct"), 510000)
        self.assertEqual(account.available, -72500)
        self.assertIsNone(self.request_payout(100))

    def test_populated_exports(self):
        from io import BytesIO

        from openpyxl import load_workbook

        self.setup_account()
        row = self.request_payout()
        self.client.force_login(self.second)
        self.post("approve", payout=row.pk)
        self.post("pay", payout=row.pk, reference="TRANSFER-X")
        for key, amount in [
            ("balances", 37500),
            ("commissions", 447500),
            ("payouts", 400000),
        ]:
            for fmt in ("pdf", "xlsx"):
                response = self.client.get(
                    "/reports/", dict(report=key, export=fmt, property=self.site.pk)
                )
                data = b"".join(response.streaming_content)
                if fmt == "pdf":
                    self.assertTrue(data.startswith(b"%PDF"))
                else:
                    self.assertIn(
                        amount, list(load_workbook(BytesIO(data)).active.values)[5]
                    )

    def test_reject_and_retry(self):
        self.setup_account()
        request = self.request_payout()
        self.client.force_login(self.second)
        self.post("reject", payout=request.pk, reason="Correct the amount")
        self.assertEqual(self.balance(), 437500)
        self.post("request", amount=100, submission=request.submission)
        self.assertEqual(LandlordPayout.objects.count(), 1)
        self.assertIsNotNone(self.request_payout(100))

    def test_monthly_rounding(self):
        self.setup_account()
        self.rent.allocated_amount = 100
        self.rent.save()
        book = accounts([self.site])[self.site.pk]
        self.assertEqual(book.total("commission"), 8)
