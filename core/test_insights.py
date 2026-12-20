from decimal import Decimal
from datetime import timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone
from openpyxl import load_workbook

from accounts.models import StaffProfile
from operations.models import CommissionTerm, Expense
from payments.models import Payment, PaymentAllocation
from properties.models import Landlord, Property, PropertyAssignment, Unit
from rent.models import RentCharge
from rent.services import next_month_date
from tenants.models import Notice, PortalAccount, Tenancy, Tenant

from .insights import MANAGER_ONLY, VIEWS


class PortfolioTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.month = self.today.replace(day=1)
        self.manager = User.objects.create_user("manager")
        self.staff = User.objects.create_user("staff")
        self.collector = User.objects.create_user("collector")
        for user, role in (
            (self.manager, "MANAGER"),
            (self.staff, "STAFF"),
            (self.collector, "COLLECTOR"),
        ):
            StaffProfile.objects.create(user=user, role=role)
        self.site = Property.objects.create(
            name="Lake Court", landlord=Landlord.objects.create(full_name="Amina")
        )
        self.hidden = Property.objects.create(
            name="Hidden site", landlord=Landlord.objects.create(full_name="Private")
        )
        for user in (self.staff, self.collector):
            PropertyAssignment.objects.create(property=self.site, staff=user)
        self.unit = Unit.objects.create(
            property=self.site, unit_number="A12", monthly_rent=500000, status="OCCUPIED"
        )
        self.lease = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name="Rose Namutebi"),
            unit=self.unit,
            start_date=self.month,
            monthly_rent=500000,
        )
        self.bill = RentCharge.objects.create(
            tenancy=self.lease, billing_month=self.month, due_date=self.today, amount=500000
        )
        self.payment = Payment.objects.create(
            tenancy=self.lease,
            method="CASH",
            status="VERIFIED",
            recorded_by=self.collector,
            payment_date=timezone.now(),
            amount=700000,
            receipt_number="CASH-101",
        )
        PaymentAllocation.objects.create(
            payment=self.payment, rent_charge=self.bill, allocated_amount=500000
        )
        self.client.force_login(self.manager)

    def report(self, key, **kwargs):
        response = self.client.get("/insights/", dict(report=key, **kwargs))
        self.assertEqual(response.status_code, 200)
        return response.context["report"]

    def test_allocations_and_commission(self):
        Expense.objects.create(
            property=self.site,
            category="Repair",
            status="PAID",
            incurred_on=self.today,
            amount=20000,
        )
        Expense.objects.create(
            property=self.site,
            category="Repair",
            status="PENDING",
            incurred_on=self.today,
            amount=30000,
        )
        CommissionTerm.objects.create(
            property=self.site,
            landlord=self.site.landlord,
            effective_month=self.month,
            created_by=self.manager,
            percent=10,
        )
        self.assertEqual(self.report("collections").rows[-1][1:], [500000, 500000, 0, 100, 700000])
        self.assertEqual(self.report("profit").footer[4], 480000)
        self.assertEqual(
            self.report("investment", property=self.site.pk, capital=10000000).rows[0][4:],
            [50000, 430000, 10000000, Decimal("4.30")],
        )
        self.assertEqual(self.report("reliability").rows[0][1:], [1, 1, 0, 0, 0, 100])

    def test_reversal_and_pending_excluded(self):
        self.payment.status = "REVERSED"
        self.payment.save()
        Payment.objects.create(
            tenancy=self.lease, method="CASH", amount=200000, recorded_by=self.collector
        )
        self.assertEqual(self.report("collections").rows[-1][2:], [0, 500000, 0, 0])
        self.assertEqual(self.report("reliability").rows[0][4], 1)
        self.assertEqual(self.report("collectors").rows[0][2:], [1, 0, 200000, 200000])

    def test_forecast_and_expiry(self):
        self.lease.end_date = next_month_date(self.month, 12)
        self.lease.save()
        forecast = self.report("forecast")
        self.assertEqual(forecast.rows[0][1:], [1, 500000, 200000, 300000])
        self.assertEqual(forecast.footer[2], 500000)
        self.assertEqual(self.report("ending").rows[0][3], self.lease.end_date)
        self.assertEqual(RentCharge.objects.count(), 1)

    def test_vacancy_and_ranking(self):
        Unit.objects.create(property=self.site, unit_number="B", monthly_rent=800000)
        Unit.objects.create(
            property=self.site, unit_number="C", monthly_rent=500000, status="MAINTENANCE"
        )
        self.assertEqual(self.report("vacancy").footer[1:], [1, 0, 800000, 800000])
        self.assertEqual(self.report("collectors").rows[0], [1, "collector", 1, 700000, 0, 700000])

    def test_scope_and_downloads(self):
        for key in VIEWS:
            pdf = self.client.get("/insights/", dict(report=key, export="pdf"))
            self.assertTrue(b"".join(pdf.streaming_content).startswith(b"%PDF"))
        self.client.force_login(self.staff)
        for key in MANAGER_ONLY:
            self.assertEqual(
                self.client.get("/insights/", dict(report=key, export="xlsx")).status_code, 400
            )
        self.assertEqual(
            self.client.get("/insights/", dict(property=self.hidden.pk)).status_code, 400
        )
        response = self.client.get("/insights/?export=workbook")
        wb = load_workbook(BytesIO(b"".join(response.streaming_content)))
        self.assertEqual(
            set(wb.sheetnames), {v[0] for k, v in VIEWS.items() if k not in MANAGER_ONLY}
        )
        self.client.force_login(self.collector)
        self.assertRedirects(
            self.client.get("/insights/"),
            "/payments/cash/workspace/",
            fetch_redirect_response=False,
        )

    def test_tenant_notifications_private(self):
        user = User.objects.create_user("resident")
        PortalAccount.objects.create(user=user, tenancy=self.lease, must_change=False)
        note = Notice.objects.create(user=user, event="1", message="My receipt")
        other = Notice.objects.create(user=self.manager, event="2", message="Private message")
        self.client.force_login(user)
        response = self.client.get("/inbox/?q=receipt")
        self.assertContains(response, "My receipt")
        self.assertNotContains(self.client.get("/inbox/"), "Private message")
        self.client.post("/inbox/", {"note": note.pk})
        self.assertEqual(Notice.objects.filter(read_at=None).get(), other)
        self.assertEqual(self.client.get("/insights/").status_code, 403)

    def test_collector_alerts_only_own(self):
        for person, ref in ((self.collector, "MINE"), (self.manager, "HIDDEN")):
            Payment.objects.create(
                tenancy=self.lease,
                amount=7500,
                method="CASH",
                recorded_by=person,
                receipt_number=ref,
            )
        self.client.force_login(self.collector)
        page = self.client.get("/inbox/")
        self.assertContains(page, "MINE")
        self.assertNotContains(page, "HIDDEN")
        self.assertEqual(self.client.post("/inbox/").status_code, 403)

    def test_register_search(self):
        self.assertContains(self.client.get("/rent/?q=Rose"), "Rose Namutebi")
        self.assertNotContains(self.client.get("/rent/?q=Other"), "Rose Namutebi")
        self.assertContains(self.client.get("/properties/?q=Amina"), "A12")
        self.assertNotContains(self.client.get("/properties/?state=VACANT"), "A12")
        self.assertContains(self.client.get("/landlords/?q=Amina"), "Lake Court")

    def test_four_month_advance_and_rent_increase(self):
        from rent.periods import snapshot
        from .views import upcoming_bills

        self.lease.recovery_from = self.month
        self.lease.save()
        snapshot(self.lease, self.month, 500000)
        first = next_month_date(self.month, 1)
        fourth = next_month_date(next_month_date(first, 1), 1)
        snapshot(self.lease, fourth, 600000)
        self.payment.amount = 2000000
        self.payment.save()
        site = Property.objects.filter(pk=self.site.pk)
        self.assertEqual(upcoming_bills(site, first - timedelta(days=1)), [])
        rows = self.report("forecast").rows
        self.assertEqual([row[4] for row in rows], [0, 0, 100000, 600000, 600000, 600000])
        self.assertEqual(
            upcoming_bills(site, fourth - timedelta(days=1)),
            [(fourth, self.lease, 100000, "Forecast")],
        )
        self.assertEqual(self.lease.rent_charges.count(), 1)

    def test_reversed_advance_cannot_fund_projected_rent(self):
        self.payment.status = "REVERSED"
        self.payment.save()
        self.assertEqual(self.report("forecast").rows[0][2:], [500000, 0, 500000])

    def test_notifications_page_boundary(self):
        for i in range(22):
            Payment.objects.create(
                tenancy=self.lease,
                amount=1000,
                method="CASH",
                recorded_by=self.collector,
                receipt_number=f"REF-{i}",
            )
        rows = []
        for number in (1, 2):
            response = self.client.get("/inbox/", dict(q="REF-", page=number))
            self.assertEqual(response.context["page"].paginator.count, 22)
            rows.extend(item.pk for k, item in response.context["items"])
        self.assertEqual(len(set(rows)), 22)

    def test_financial_statement_download(self):
        from django.urls import reverse

        response = self.client.get(
            reverse("tenant-financial-profile", args=[self.lease.tenant_id]), {"export": "pdf"}
        )
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn("no-store", response["Cache-Control"])

    def test_maintenance_actions_are_manager_only(self):
        from operations.models import MaintenanceRequest

        repair = MaintenanceRequest.objects.create(
            tenancy=self.lease, unit=self.unit, property=self.site, description="Leaking tap"
        )
        data = {"id": repair.pk, "status": "IN_PROGRESS"}
        self.assertContains(self.client.get("/inbox/"), "Update request")
        self.assertEqual(self.client.post("/inbox/", data).status_code, 302)
        repair.refresh_from_db()
        self.assertEqual(repair.status, "IN_PROGRESS")
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get("/inbox/"), "Update request")
        self.assertEqual(self.client.post("/inbox/", data).status_code, 403)
