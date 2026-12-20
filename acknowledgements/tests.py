from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.inactivity import LAST
from accounts.models import StaffProfile
from operations.models import MaintenanceRequest
from payments.models import CashHandover
from properties.models import Landlord, Property, Unit, PropertyAssignment
from tenants.models import Notice, Tenant, Tenancy, PortalAccount
from .models import Acknowledgement


class ReminderTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_superuser("manager")
        self.other = User.objects.create_superuser("other")
        self.staff = User.objects.create_user("staff")
        StaffProfile.objects.create(user=self.staff, role="STAFF")
        self.collector = User.objects.create_user("cashier")
        StaffProfile.objects.create(user=self.collector, role="COLLECTOR")
        self.tenant = User.objects.create_user("resident")
        self.site = Property.objects.create(
            name="Court", landlord=Landlord.objects.create(full_name="Owner")
        )
        self.unit = Unit.objects.create(property=self.site, unit_number="B1", monthly_rent=450000)
        self.lease = Tenancy.objects.create(
            unit=self.unit,
            tenant=Tenant.objects.create(full_name="Alice"),
            monthly_rent=450000,
            start_date=timezone.localdate(),
        )
        PortalAccount.objects.create(user=self.tenant, tenancy=self.lease, must_change=False)
        self.login(self.manager)

    def login(self, user):
        self.client.force_login(user)
        self.url = reverse("notification-reminders") + f"?user={user.pk}"

    def poll(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()

    def ack(self, data):
        return self.client.post(self.url, {"token": [item["token"] for item in data["items"]]})

    def repair(self, priority):
        return MaintenanceRequest.objects.create(
            priority=priority,
            description="Leak",
            property=self.site,
            unit=self.unit,
            tenancy=self.lease,
        )

    def test_exact_five_minutes_and_changed_version(self):
        row = self.repair("HIGH")
        with patch(
            "acknowledgements.views.timezone.now",
            return_value=row.updated_at + timedelta(seconds=299),
        ):
            result = self.poll()
            self.assertEqual(result["items"], [])
            self.assertEqual(result["next"], 1)
        with patch(
            "acknowledgements.views.timezone.now",
            return_value=row.updated_at + timedelta(seconds=300),
        ):
            result = self.poll()
            self.assertTrue(result["mandatory"])
            self.assertEqual(result["items"][0]["priority"], "Important")
            self.assertEqual(self.ack(result).status_code, 200)
            self.assertEqual(self.poll()["items"], [])
        row.priority = "URGENT"
        row.save()
        self.assertEqual(self.poll()["items"][0]["priority"], "Critical")
        self.assertEqual(self.ack(result).status_code, 409)

    def test_collectors_and_managers_acknowledge_independently(self):
        handover = CashHandover.objects.create(
            collector=self.collector,
            expected=200000,
            declared=200000,
            counted=160000,
            received_at=timezone.now(),
            received_by=self.manager,
        )
        data = self.poll()
        self.assertTrue(data["mandatory"])
        self.assertEqual(self.ack(data).status_code, 200)
        # A second tab may post the same acknowledgement. It must be idempotent.
        self.assertEqual(self.ack(data).status_code, 200)
        self.assertEqual(Acknowledgement.objects.count(), 1)
        self.assertContains(self.client.get("/inbox/"), "Still open")
        self.assertEqual(self.poll()["items"], [])
        self.login(self.collector)
        self.assertTrue(self.poll()["mandatory"])
        self.assertEqual(self.ack(data).status_code, 200)
        self.assertEqual(Acknowledgement.objects.count(), 2)
        handover.refresh_from_db()
        self.assertEqual(handover.discrepancy, -40000)

    def test_staff_and_tenant_scope(self):
        self.repair("URGENT")
        data = self.poll()
        self.login(self.staff)
        self.assertEqual(self.poll()["items"], [])
        self.assertEqual(self.ack(data).status_code, 409)
        PropertyAssignment.objects.create(staff=self.staff, property=self.site)
        self.assertTrue(self.poll()["mandatory"])
        self.login(self.tenant)
        self.assertEqual(self.poll()["items"], [])
        self.assertEqual(self.ack(data).status_code, 409)
        self.assertFalse(Acknowledgement.objects.exists())

    def test_tenant_read_and_information_only(self):
        self.login(self.tenant)
        for event in ("verified-4", "late-3", "due-6"):
            Notice.objects.create(user=self.tenant, event=event, message=event)
        Notice.objects.filter(user=self.tenant).update(
            created_at=timezone.now() - timedelta(minutes=6)
        )
        data = self.poll()
        self.assertTrue(data["mandatory"])
        self.assertEqual(len(data["items"]), 1)
        result = self.ack(data).json()
        self.assertFalse(result["mandatory"])
        self.assertEqual(result["items"][0]["message"], "due-6")
        self.assertEqual(self.ack(result).json()["items"], [])
        self.assertEqual(Notice.objects.get(read_at=None).event, "verified-4")
        self.assertEqual(Acknowledgement.objects.count(), 2)

    def test_idle_deadline_and_authentication(self):
        session = self.client.session
        session[LAST] -= 120
        last = session[LAST]
        session.save()
        self.poll()
        self.assertEqual(self.client.session[LAST], last)
        self.assertEqual(self.client.get(self.url + "0").status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 401)

    def test_batches_and_closed_work(self):
        for i in range(13):
            self.repair("URGENT")
        data = self.poll()
        self.assertEqual(len(data["items"]), 12)
        self.assertEqual(len(self.ack(data).json()["items"]), 1)
        MaintenanceRequest.objects.update(status="COMPLETED")
        self.assertEqual(self.poll()["items"], [])

    def test_before_migration(self):
        with patch("acknowledgements.views.ready", return_value=False):
            self.assertEqual(self.client.get(self.url).status_code, 503)
            self.assertEqual(self.client.get("/inbox/").status_code, 200)

    def test_batch_with_stale_item_rolls_back(self):
        self.repair("URGENT")
        data = self.poll()
        data["items"].append({"token": "repairs:999:stale"})
        self.assertEqual(self.ack(data).status_code, 409)
        self.assertFalse(Acknowledgement.objects.exists())

    def test_inbox_mark_read_and_csrf(self):
        from django.test import Client

        self.repair("URGENT")
        data = self.poll()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.manager)
        body = {"token": data["items"][0]["token"], "inbox": "1"}
        self.assertEqual(client.post(self.url, body).status_code, 403)
        client.get("/inbox/")
        self.assertEqual(
            client.post(
                self.url, body, HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value
            ).status_code,
            302,
        )
        self.assertEqual(self.poll()["items"], [])

    def test_popup_in_each_workspace(self):
        for user, name in [
            (self.manager, "dashboard"),
            (self.manager, "admin:index"),
            (self.staff, "dashboard"),
            (self.tenant, "portal"),
            (self.collector, "collector-workspace"),
        ]:
            self.login(user)
            self.assertContains(self.client.get(reverse(name)), 'id="notice-review"', count=1)
