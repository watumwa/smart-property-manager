from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import StaffProfile


class CollectorSessionTests(TestCase):
    def setUp(self):
        self.credentials = {"username": "mobile_collector", "password": "collector-test-only"}
        self.user = User.objects.create_user(**self.credentials)
        self.profile = StaffProfile.objects.create(user=self.user, role="COLLECTOR")

    def test_login_and_logout(self):
        workspace = reverse("collector-workspace")
        response = self.client.post(reverse("login"), self.credentials)
        self.assertRedirects(response, workspace, fetch_redirect_response=False)
        self.assertEqual(self.client.session.get_expiry_age(), 1800)
        response = self.client.get(workspace)
        self.assertContains(response, "Record cash")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertContains(self.client.get(reverse("cash-custody")), "Handover history")
        self.client.post(reverse("logout"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(workspace).status_code, 302)

    def test_inactive_collector(self):
        self.profile.is_active = False
        self.profile.save()
        response = self.client.post(reverse("login"), self.credentials)
        self.assertContains(response, "inactive")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_resume_and_expired_post(self):
        target = reverse("cash-custody")
        response = self.client.post(reverse("login"), {**self.credentials, "next": target})
        self.assertRedirects(response, target, fetch_redirect_response=False)
        self.client.logout()
        response = self.client.post(reverse("cash-handover-submit"))
        self.assertRedirects(response, reverse("login") + "?expired=1", fetch_redirect_response=False)
        self.assertEqual(self.client.post(reverse("cash-sync")).status_code, 401)

    def test_session_check_does_not_renew_login(self):
        self.client.post(reverse("login"), self.credentials)
        response = self.client.get(reverse("collector-session"))
        self.assertEqual(response.json(), {"collector": str(self.user.pk)})
        self.assertNotIn("sessionid", response.cookies)
        self.client.logout()
        self.assertEqual(self.client.get(reverse("collector-session")).status_code, 401)
