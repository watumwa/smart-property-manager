from django.test import TestCase
from django.urls import reverse


class PwaTests(TestCase):
    def test_public_manifest(self):
        response = self.client.get(reverse("pwa-manifest"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["display"], "standalone")

    def test_worker_and_offline(self):
        response = self.client.get(reverse("pwa-worker"))
        self.assertEqual(response["Service-Worker-Allowed"], "/")
        self.assertContains(response, "spm-public-v3")
        self.assertContains(self.client.get(reverse("pwa-offline")), "offline")

    def test_icons(self):
        for size in (192, 512):
            response = self.client.get(reverse(f"pwa-icon-{size}"))
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(response.content[:8], b"\x89PNG\r\n\x1a\n")

    def test_logged_out_install(self):
        self.assertContains(
            self.client.get("/accounts/login/"), "serviceWorker.register"
        )
        manifest = self.client.get("/manifest.webmanifest").json()
        self.assertIn("maskable", [icon["purpose"] for icon in manifest["icons"]])
        for icon in manifest["icons"]:
            self.assertEqual(self.client.get(icon["src"]).status_code, 200)

    def test_review_order(self):
        from types import SimpleNamespace

        from .alerts import next_review

        request = SimpleNamespace(_alert_counts={"variance": 1, "payments": 4})
        self.assertEqual(next_review(request, 5)[3], "/inbox/?category=variance")
        request._alert_counts["variance"] = 0
        self.assertEqual(next_review(request, 5)[3], "/inbox/?category=payments")
        request._alert_counts = {}
        self.assertEqual(next_review(request, 5)[3], "/arrears/")
        self.assertIsNone(next_review(request, 0))
