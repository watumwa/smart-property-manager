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
        self.assertContains(response, "spm-public-v2")
        self.assertContains(self.client.get(reverse("pwa-offline")), "offline")

    def test_icons(self):
        for size in (192, 512):
            response = self.client.get(reverse(f"pwa-icon-{size}"))
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(response.content[:8], b"\x89PNG\r\n\x1a\n")
