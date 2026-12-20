from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from properties.models import Landlord, Property, Unit
from tenants.models import PortalAccount, Tenancy, Tenant

from .inactivity import LAST
from .models import StaffProfile


class InactivityTests(TestCase):
    def setUp(self):
        self.url = reverse("session-idle")
        self.user = User.objects.create_user("timer", password="test-only")
        self.profile = StaffProfile.objects.create(user=self.user, role="COLLECTOR")
        self.client.force_login(self.user)

    def test_roles(self):
        for role, seconds in [("MANAGER", 900), ("STAFF", 1200), ("COLLECTOR", 600)]:
            with self.subTest(role=role):
                self.profile.role = role
                self.profile.save()
                self.client.force_login(User.objects.get(pk=self.user.pk))
                self.assertEqual(self.client.session.get_expiry_age(), seconds)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        self.assertEqual(self.client.session.get_expiry_age(), 900)

    def test_tenant_can_extend_even_during_password_change(self):
        tenant = User.objects.create_user("resident")
        prop = Property.objects.create(name="Court", landlord=Landlord.objects.create(full_name="Owner"))
        unit = Unit.objects.create(property=prop, unit_number="1", monthly_rent=500000)
        lease = Tenancy.objects.create(unit=unit, tenant=Tenant.objects.create(full_name="Test"),
                                       monthly_rent=500000, start_date=date.today())
        PortalAccount.objects.create(user=tenant, tenancy=lease, must_change=True)
        self.client.force_login(tenant)
        self.assertEqual(self.client.session.get_expiry_age(), 1800)
        self.assertEqual(self.client.post(self.url, {"user": tenant.pk}).json()["remaining"], 1800)

    def test_check_and_sync_do_not_extend(self):
        last = self.client.session[LAST]
        with patch("accounts.inactivity.time.time", return_value=last + 480):
            self.assertEqual(self.client.get(self.url).json()["remaining"], 120)
            self.client.get(reverse("collector-session"))
            self.client.post(reverse("cash-sync"), {})
            self.assertEqual(self.client.session[LAST], last)

    def test_expired_session_rejects_renewal(self):
        session = self.client.session
        session[LAST] -= 600
        session.save()
        self.assertEqual(self.client.post(self.url, {"user": self.user.pk}).status_code, 401)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_renew_and_role_change(self):
        session = self.client.session
        session[LAST] -= 550
        session.save()
        self.assertEqual(self.client.post(self.url, {"user": self.user.pk}).json()["remaining"], 600)
        self.profile.role = "STAFF"
        self.profile.save()
        self.assertGreater(self.client.get(self.url).json()["remaining"], 1190)

    def test_csrf_and_identity_required(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(self.url, {"user": self.user.pk}).status_code, 403)
        response = client.get(reverse("collector-workspace"))
        self.assertContains(response, "Stay signed in")
        token = client.cookies["csrftoken"].value
        self.assertEqual(client.post(self.url, {"user": "other"}, HTTP_X_CSRFTOKEN=token).status_code, 403)
        self.assertEqual(client.post(self.url, {"user": self.user.pk}, HTTP_X_CSRFTOKEN=token).status_code, 200)

    def test_expired_form_redirects_without_posting(self):
        session = self.client.session
        session[LAST] -= 601
        session.save()
        response = self.client.post(reverse("record-cash-payment"), {})
        self.assertRedirects(response, reverse("login") + "?expired=1", fetch_redirect_response=False)
