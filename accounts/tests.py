from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from .models import StaffProfile

class CollectorBoundaryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("collector", password="test-password")
        self.profile = StaffProfile.objects.create(user=self.user, role="COLLECTOR")
        self.client.force_login(self.user)

    def test_dashboard_redirects_to_workspace(self):
        self.assertRedirects(self.client.get(reverse("dashboard")), reverse("collector-workspace"), fetch_redirect_response=False)

    def test_reports_are_restricted(self):
        self.assertRedirects(self.client.get(reverse("reports")), reverse("collector-workspace"), fetch_redirect_response=False)

    def test_verification_is_forbidden(self):
        self.assertEqual(self.client.post(reverse("verify-payment", args=[1])).status_code, 403)

    def test_inactive_collector_is_denied(self):
        self.profile.is_active = False
        self.profile.save()
        self.assertEqual(self.client.get(reverse("collector-workspace")).status_code, 403)
