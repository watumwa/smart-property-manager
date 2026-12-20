from datetime import date, timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase

from properties.models import Landlord, Property, PropertyAssignment, Unit
from tenants.models import Tenancy, Tenant
from .models import RentCharge


class RentCalendarTests(TestCase):
    def setUp(self):
        self.user = User.objects.create(username="assigned")
        self.client.force_login(self.user)
        self.owner = Landlord.objects.create(full_name="Owner")
        self.site = Property.objects.create(name="North", landlord=self.owner)
        PropertyAssignment.objects.create(property=self.site, staff=self.user)
        clock = patch("django.utils.timezone.localdate", return_value=date(2026, 12, 20))
        clock.start()
        self.addCleanup(clock.stop)

    def bill(self, unit, day=19, site=None):
        due = date(2026, 12, day)
        lease = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name=f"Resident {unit}"),
            unit=Unit.objects.create(property=site or self.site, unit_number=unit, monthly_rent=450000),
            start_date=due, monthly_rent=450000, due_day=day, grace_days=5,
        )
        return RentCharge.objects.create(
            tenancy=lease, billing_month=due.replace(day=1), period_start=due,
            period_end=due + timedelta(days=30), amount=450000, due_date=due,
            grace_days_snapshot=5,
        )

    def test_due_and_grace_share_one_bill(self):
        bill = self.bill("A11")
        self.bill("B2", 12)
        self.bill("Private", site=Property.objects.create(name="South", landlord=self.owner))
        for day in (19, 24):
            response = self.client.get(f"/calendar/?month=2026-12&day=2026-12-{day}")
            self.assertEqual(response.context["total"], 900000)
            self.assertEqual(response.context["page"].paginator.count, 1)
            self.assertContains(response, f'/payments/?lease={bill.tenancy_id}')
            self.assertNotContains(response, "Private")
            self.assertContains(response, 'class="rm-today"')
            self.assertContains(response, "Grace ends")
        filtered = self.client.get(f"/calendar/?q=A11&property={self.site.pk}&month=2026-12")
        self.assertContains(filtered, f"q=A11&amp;property={self.site.pk}&amp;month=2027-01")
        self.assertNotContains(filtered, "Resident B2")

    def test_busy_day_and_list(self):
        for i in range(26):
            self.bill(str(i))
        response = self.client.get("/calendar/?month=2026-12&day=2026-12-19&page=2")
        self.assertContains(response, "+24")
        self.assertEqual(len(response.context["page"]), 1)
        self.assertEqual(response.context["period_count"], 26)
        listing = self.client.get("/calendar/?month=2026-12&view=list&day=2026-12-22")
        self.assertNotContains(listing, '<div class="rm-grid">')
        self.assertEqual(len(listing.context["page"]), 25)

    def test_leap_year_forecast_empty_day_and_other_views(self):
        self.bill("B4")
        response = self.client.get("/calendar/?month=2028-02")
        self.assertContains(response, 'datetime="2028-02-29"')
        self.assertEqual(response.context["total"], 0)
        self.assertEqual(response.context["page"][0]["status"], "Forecast")
        self.assertContains(self.client.get("/calendar/?month=2028-02&day=2028-02-29"),
                            "No rent due dates")
        for path in ("/arrears/", "/collections/"):
            self.assertNotContains(self.client.get(path), 'id="month-grid"')
