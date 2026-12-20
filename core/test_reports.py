from datetime import timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import StaffProfile
from operations.models import Expense
from payments.models import Payment, PaymentAllocation
from properties.models import Landlord, Property, PropertyAssignment, Unit
from rent.models import LateFeeAssessment, RentCharge
from tenants.models import DepositEntry, PortalAccount, Tenancy, Tenant

from .reports import MANAGEMENT, TITLES


class ReportTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create(username="manager", is_superuser=True)
        self.client.force_login(self.manager)
        self.today = timezone.localdate()
        self.site = Property.objects.create(
            name="Lake Court",
            landlord=Landlord.objects.create(full_name="Landlord One"),
        )
        unit = Unit.objects.create(
            property=self.site, unit_number="A1", monthly_rent=500000, status="OCCUPIED"
        )
        self.lease = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name="=1+2"),
            unit=unit,
            start_date=self.today,
            monthly_rent=500000,
        )
        self.hidden = Property.objects.create(
            name="Hidden Court",
            landlord=Landlord.objects.create(full_name="Other Owner"),
        )
        self.other = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name="Other Person"),
            unit=Unit.objects.create(
                property=self.hidden, unit_number="B", monthly_rent=100
            ),
            monthly_rent=100,
        )
        self.bill = RentCharge.objects.create(
            tenancy=self.lease,
            billing_month=self.today.replace(day=1),
            due_date=self.today,
            amount=500000,
        )
        self.p = Payment.objects.create(
            tenancy=self.lease,
            payment_date=timezone.now(),
            method="CASH",
            amount=550000,
            status="VERIFIED",
        )
        PaymentAllocation.objects.create(
            payment=self.p, rent_charge=self.bill, allocated_amount=500000
        )
        Payment.objects.create(
            tenancy=self.other,
            payment_date=timezone.now(),
            method="CASH",
            amount=200,
            status="VERIFIED",
        )
        for status in ("REVERSED", "REJECTED", "PENDING"):
            Payment.objects.create(
                tenancy=self.lease,
                amount=100,
                payment_date=timezone.now(),
                status=status,
            )
        self.params = {"property": self.site.pk}

    def response(self, key, **kwargs):
        return self.client.get("/reports/", dict(self.params, report=key, **kwargs))

    def report(self, key):
        return self.response(key).context["report"]

    def test_reconcile(self):
        Expense.objects.create(
            property=self.site,
            amount=12000,
            status="PAID",
            incurred_on=self.today,
            category="Repairs",
        )
        for ref, kind, amount in [
            ("a", "RECEIPT", 100000),
            ("b", "REFUND", 25000),
            ("c", "DEDUCTION", 5000),
        ]:
            DepositEntry.objects.create(
                tenancy=self.lease,
                actor=self.manager,
                reference=ref,
                kind=kind,
                amount=amount,
            )
        for key in ["daily", "monthly", "methods"]:
            self.assertEqual(self.report(key).footer[1:], [1, 500000, 0, 50000, 550000, 0])
        self.assertEqual(
            self.report("statement").footer[2:],
            [500000, 0, 50000, 12000, 488000, 70000],
        )
        self.assertEqual(self.report("movements").footer[-1], 70000)
        self.assertEqual(self.report("payments").footer[-1], 550000)
        self.assertEqual(
            self.report("portfolio").footer[1:], [500000, 500000, 0, 550000, 0]
        )
        self.assertEqual(self.client.get("/").context["rate"], 100)
        self.assertEqual(self.client.get("/").context["received"], 550200)

    def test_dates_and_access(self):
        self.assertEqual(self.response("rent", end="2001-01-01").status_code, 400)
        self.assertEqual(
            self.response("rent", landlord=self.hidden.landlord_id).status_code, 400
        )
        staff = User.objects.create(username="staff")
        StaffProfile.objects.create(user=staff)
        PropertyAssignment.objects.create(staff=staff, property=self.site)
        self.client.force_login(staff)
        self.assertEqual(
            self.response(
                "payments", property=self.hidden.pk, export="xlsx"
            ).status_code,
            400,
        )
        for key in MANAGEMENT:
            self.assertEqual(self.response(key, export="pdf").status_code, 400)
        response = self.client.get("/reports/?export=workbook")
        book = load_workbook(BytesIO(b"".join(response.streaming_content)))
        self.assertEqual(
            set(book.sheetnames),
            {TITLES[key] for key in TITLES if key not in MANAGEMENT},
        )
        self.assertNotIn("Other Person", str(list(book[TITLES["payments"]].values)))
        resident = User.objects.create(username="tenant")
        PortalAccount.objects.create(
            user=resident, tenancy=self.lease, must_change=False
        )
        self.client.force_login(resident)
        self.assertEqual(self.client.get("/reports/?export=workbook").status_code, 403)

    def test_aging(self):
        due = self.today - timedelta(days=36)
        old = RentCharge.objects.create(
            tenancy=self.lease,
            billing_month=due.replace(day=1),
            due_date=due,
            amount=500000,
            grace_days_snapshot=5,
        )
        for i, status in enumerate(["ACTIVE", "WAIVED", "REVERSED"]):
            LateFeeAssessment.objects.create(
                rent_charge=old,
                assessment_date=self.today - timedelta(days=i),
                status=status,
                amount=10000,
            )
        self.assertEqual(
            self.report("arrears").rows[0][4:], [31, "31–60", 500000, 10000, 510000]
        )
        self.assertEqual(self.client.get("/").context["outstanding"], 510000)
        self.assertEqual(
            self.response("fees", start=due).context["report"].footer[5:],
            [30000, 10000, 0, 10000],
        )

    def test_downloads(self):
        for key in TITLES:
            res = self.response(key, export="pdf")
            self.assertEqual(res.status_code, 200)
            self.assertTrue(b"".join(res.streaming_content).startswith(b"%PDF"))
            self.assertIn("no-store", res["Cache-Control"])
        res = self.response("payments", export="workbook")
        book = load_workbook(BytesIO(b"".join(res.streaming_content)))
        self.assertEqual(len(book.sheetnames), len(TITLES))
        sheet = book[TITLES["payments"]]
        self.assertEqual(sheet["D6"].data_type, "s")
        self.assertEqual(sheet["D6"].value, "=1+2")
        self.assertEqual(sheet["I10"].value, 550000)
        self.assertEqual(sheet["A6"].value.date(), self.today)

    def test_forecasts_cross_month_without_posting(self):
        from datetime import date

        from .views import upcoming_bills

        lease = Tenancy.objects.create(
            unit=self.other.unit,
            tenant=self.lease.tenant,
            monthly_rent=300,
            start_date=date(2027, 1, 2),
            due_day=2,
            status="PENDING",
        )
        self.other.status = "ENDED"
        self.other.save()
        lease.status = "ACTIVE"
        lease.save()
        self.assertEqual(
            upcoming_bills(
                Property.objects.filter(pk=self.hidden.pk), date(2027, 1, 29)
            ),
            [(date(2027, 2, 2), lease, 300, "Forecast")],
        )
        self.assertFalse(lease.rent_charges.exists())
