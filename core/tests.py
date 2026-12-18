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
        from tenants.models import Tenant, Tenancy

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
