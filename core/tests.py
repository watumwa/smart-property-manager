from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from accounts.models import StaffProfile
from rent.services import safe_due_date


class RentDateTests(TestCase):
    def test_due_date_clamps_to_month_end(self):
        self.assertEqual(safe_due_date(2026, 2, 28), date(2026, 2, 28))


class DashboardPropertyScopeTests(TestCase):
    def test_staff_dashboard_only_contains_assigned_property(self):
        from properties.models import Landlord, Property, PropertyAssignment, Unit
        from rent.models import RentCharge
        from tenants.models import Tenancy, Tenant

        landlord = Landlord.objects.create(full_name="Landlord")
        assigned_property = Property.objects.create(
            landlord=landlord,
            name="Assigned",
            address="Kampala",
        )
        other_property = Property.objects.create(
            landlord=landlord,
            name="Hidden",
            address="Entebbe",
        )
        assigned_unit = Unit.objects.create(
            property=assigned_property,
            unit_number="A1",
            monthly_rent=Decimal("100.00"),
        )
        hidden_unit = Unit.objects.create(
            property=other_property,
            unit_number="B1",
            monthly_rent=Decimal("900.00"),
        )
        assigned_tenant = Tenant.objects.create(full_name="Visible Tenant")
        hidden_tenant = Tenant.objects.create(full_name="Hidden Tenant")
        assigned_tenancy = Tenancy.objects.create(
            tenant=assigned_tenant,
            unit=assigned_unit,
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("100.00"),
        )
        hidden_tenancy = Tenancy.objects.create(
            tenant=hidden_tenant,
            unit=hidden_unit,
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("900.00"),
        )
        RentCharge.objects.create(
            tenancy=assigned_tenancy,
            billing_month=date(2026, 1, 1),
            amount=Decimal("100.00"),
            due_date=date(2026, 1, 5),
        )
        RentCharge.objects.create(
            tenancy=hidden_tenancy,
            billing_month=date(2026, 1, 1),
            amount=Decimal("900.00"),
            due_date=date(2026, 1, 5),
        )
        user = User.objects.create_user("staff", password="password")
        StaffProfile.objects.create(user=user, role="STAFF")
        PropertyAssignment.objects.create(property=assigned_property, staff=user)
        self.client.force_login(user)

        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["property_count"], 1)
        self.assertEqual(response.context["unit_count"], 1)
        self.assertEqual(response.context["tenant_count"], 1)
        self.assertEqual(response.context["outstanding"], Decimal("100.00"))
        self.assertNotContains(response, "Hidden Tenant")


class WorkspaceTests(TestCase):
    def setUp(self):
        from django.utils import timezone

        from properties.models import Landlord, Property, Unit
        from tenants.models import Tenancy, Tenant

        self.user = User.objects.create(username="workspace", is_superuser=True)
        self.client.force_login(self.user)
        self.site = Property.objects.create(
            name="View", landlord=Landlord.objects.create(full_name="Landlord")
        )
        self.lease = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name="Anna"),
            unit=Unit.objects.create(
                property=self.site, unit_number="A", monthly_rent=1000
            ),
            start_date=timezone.localdate(),
            end_date=timezone.localdate(),
            monthly_rent=1000,
        )

    def test_receipts_and_expiry(self):
        from django.utils import timezone

        from payments.models import Payment

        for status, amount in [("VERIFIED", 500), ("PENDING", 100), ("REVERSED", 700)]:
            Payment.objects.create(
                tenancy=self.lease,
                amount=amount,
                status=status,
                payment_date=timezone.now(),
            )
        response = self.client.get("/")
        self.assertEqual(
            [total for _, total in response.context["trend"]], [0, 0, 0, 0, 0, 500]
        )
        self.assertContains(response, "data-period=", count=6)
        self.assertEqual(list(response.context["expiring"]), [self.lease])
        self.client.force_login(User.objects.create(username="other"))
        hidden = self.client.get("/")
        self.assertEqual(hidden.context["peak"], 0)
        self.assertFalse(hidden.context["expiring"])

    def test_filter_and_page(self):
        from tenants.models import Tenant

        Tenant.objects.bulk_create([Tenant(full_name=f"Tom {n:02}") for n in range(26)])
        response = self.client.get("/tenants/?sort=reverse&q=Tom&page=2")
        self.assertContains(response, "Tom 00")
        self.assertNotContains(response, "Tom 25")
        active = self.client.get("/tenants/?state=ACTIVE")
        self.assertContains(active, "Anna")
        self.assertNotContains(active, "Tom 00")

    def test_panel_fallback(self):
        for path in ("/properties/", "/operations/expenses/"):
            self.assertContains(self.client.get(path), 'id="entry-panel"')
            self.assertContains(self.client.get(path + "new/"), "data-entry-body")
