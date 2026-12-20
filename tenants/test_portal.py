from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from operations.models import MaintenanceRequest
from payments.mobile import reconcile, start
from payments.models import Payment
from payments.services import record_cash_payment, verify_and_allocate
from properties.models import Landlord, Property, Unit
from rent.services import generate_charge_for_tenancy

from .models import PortalAccount, Tenancy, Tenant
from .notices import reminders


class PortalTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create(username="Manager", is_superuser=True)
        self.user = User.objects.create(username="resident")
        self.site = Property.objects.create(
            name="Lakeside", landlord=Landlord.objects.create(full_name="Owner")
        )
        self.today = timezone.localdate()
        self.lease = self.move("A")
        self.other = self.move("B")
        self.account = PortalAccount.objects.create(
            user=self.user, tenancy=self.lease, must_change=False
        )
        self.client.force_login(self.user)

    def move(self, number):
        unit = Unit.objects.create(
            property=self.site,
            unit_number=number,
            monthly_rent=200000,
            status="OCCUPIED",
        )
        lease = Tenancy.objects.create(
            unit=unit,
            tenant=Tenant.objects.create(full_name="Resident " + number),
            monthly_rent=200000,
            start_date=self.today,
        )
        generate_charge_for_tenancy(lease, self.today)
        return lease

    def test_separation(self):
        self.assertRedirects(self.client.get("/"), "/portal/")
        self.assertContains(self.client.get("/portal/"), "200,000")
        for url in (
            "/payments/",
            "/properties/",
            "/tenants/new/",
            "/admin/",
            "/collections/",
            "/arrears/",
        ):
            self.assertEqual(self.client.get(url).status_code, 403)
        for lease, status in ((self.lease, 200), (self.other, 404)):
            p = record_cash_payment(lease, 100, timezone.now(), self.manager)
            path = f"/payments/{p.pk}/receipt/"
            self.assertEqual(self.client.get(path).status_code, 404)
            verify_and_allocate(p, self.manager)
            self.assertEqual(self.client.get(path).status_code, status)
            self.assertEqual(
                self.client.get(
                    f"/tenants/tenancies/{lease.pk}/statement/"
                ).status_code,
                status,
            )
        self.assertEqual(self.user.rental_notices.count(), 1)

    def test_repairs(self):
        self.client.post(
            "/portal/",
            dict(priority="HIGH", description="Leaking tap", tenancy=self.other.pk),
        )
        repair = MaintenanceRequest.objects.get()
        self.assertEqual(repair.tenancy, self.lease)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get("/inbox/"), "Leaking tap")
        self.client.post("/inbox/", dict(id=repair.pk, status="IN_PROGRESS"))
        self.assertEqual(self.user.rental_notices.count(), 1)

    def test_access(self):
        self.client.force_login(self.manager)
        url = f"/agreements/{self.other.pk}/access/"
        pwd = uuid4().hex + "Z!"
        self.assertEqual(
            self.client.post(
                url, dict(username="test2", password1=pwd, password2=pwd)
            ).status_code,
            302,
        )
        resident = User.objects.get(username="test2")
        self.client.force_login(resident)
        self.assertRedirects(self.client.get("/portal/"), "/portal/password/")
        new = uuid4().hex + "A!"
        self.assertRedirects(
            self.client.post(
                "/portal/password/",
                dict(old_password=pwd, new_password1=new, new_password2=new),
            ),
            "/portal/",
        )
        self.client.force_login(self.manager)
        self.client.post(url, {"action": "disable"})
        resident.refresh_from_db()
        self.assertFalse(resident.is_active)

    def test_reminders(self):
        reminders(self.today)
        reminders(self.today)
        self.assertContains(self.client.get("/inbox/"), "scheduled")
        self.assertEqual(self.user.rental_notices.count(), 1)
        note = self.user.rental_notices.get()
        self.assertEqual(self.client.post("/inbox/").status_code, 403)
        self.assertTrue(self.user.rental_notices.filter(read_at=None).exists())
        self.assertRedirects(self.client.post("/inbox/", {"note": note.pk}), "/inbox/")
        self.assertFalse(self.user.rental_notices.filter(read_at=None).exists())

    def test_delete_and_edit(self):
        self.client.force_login(self.manager)
        unit = Unit.objects.create(
            property=self.site, unit_number="new", monthly_rent=40
        )
        self.assertContains(self.client.get("/properties/"), "Edit property")
        self.assertContains(self.client.get("/tenants/"), "Resident A")
        self.client.post(
            f"/properties/unit/{unit.pk}/edit/",
            dict(unit_number="C", monthly_rent=300, status="VACANT"),
        )
        unit.refresh_from_db()
        self.assertEqual(unit.unit_number, "C")
        url = f"/properties/unit/{unit.pk}/delete/"
        self.assertContains(self.client.get(url), "cannot be undone")
        self.client.post(url, dict(confirm="yes"))
        self.assertFalse(Unit.objects.filter(pk=unit.pk).exists())
        self.client.post(
            f"/properties/unit/{self.lease.unit_id}/delete/", dict(confirm="yes")
        )
        self.assertTrue(Unit.objects.filter(pk=self.lease.unit_id).exists())

    def test_cash_retry_and_approval(self):
        self.client.force_login(self.manager)
        data = dict(
            submission=uuid4(),
            amount=100,
            tenancy=self.lease.pk,
            payment_date=timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
        )
        for _ in range(2):
            self.client.post("/payments/cash/record/", data)
        cash = Payment.objects.get()
        url = f"/payments/{cash.pk}/verify/"
        self.client.post(url)
        cash.refresh_from_db()
        self.assertEqual(cash.status, "PENDING")
        self.client.force_login(
            User.objects.create(username="second", is_superuser=True)
        )
        self.client.post(url)
        cash.refresh_from_db()
        self.assertEqual(cash.status, "VERIFIED")

    def test_disabled(self):
        self.assertEqual(self.client.post("/portal/pay/").status_code, 403)

    @override_settings(RENT_PROVIDER="test", RENT_MERCHANT="merchant")
    @patch("payments.mobile.provider")
    def test_provider_results(self, provider):
        for lease, amount, status in [
            (self.lease, 5000, "SUCCESS"),
            (self.other, 50, "REVIEW"),
        ]:
            attempt = start(lease, dict(amount=5000, phone="0770000000", network="MTN"))
            provider.return_value.lookup.return_value = dict(
                status="SUCCESS",
                merchant="merchant",
                reference=str(attempt.reference),
                amount=amount,
                currency="UGX",
                transaction_id=str(uuid4()),
                received_at=timezone.now(),
            )
            reconcile(attempt.pk)
            reconcile(attempt.pk)
            attempt.refresh_from_db()
            self.assertEqual(attempt.status, status)
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(self.lease.rent_charges.get().balance, 195000)

    def test_clean_initial_wizard_and_invalid_cash(self):
        self.client.force_login(self.manager)
        wizard = self.client.get("/tenants/new/")
        self.assertFalse(wizard.context["form"].is_bound)
        self.assertNotContains(wizard, 'aria-invalid="true"')
        self.assertContains(wizard, 'data-step="Review"')
        response = self.client.post(
            "/payments/cash/record/",
            dict(
                submission=uuid4(),
                tenancy=self.lease.pk,
                amount="-2",
                payment_date=timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            ),
        )
        self.assertContains(response, 'aria-invalid="true"')
        self.assertFalse(Payment.objects.exists())
