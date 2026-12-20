from datetime import timedelta
from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import StaffProfile
from properties.models import Landlord, Property, Unit, PropertyAssignment
from tenants.models import PortalAccount, Tenant, Tenancy
from tenants.workflow import adjust, deposit, held
from .inspections import AREAS
from .models import Inspection, InspectionPhoto


def picture():
    data = BytesIO()
    Image.new("RGB", (50, 50), "green").save(data, "PNG")
    return SimpleUploadedFile("room.png", data.getvalue(), content_type="image/png")


class ClearanceTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_superuser("manager")
        self.tenant = User.objects.create_user("resident")
        self.staff = User.objects.create_user("staff")
        StaffProfile.objects.create(user=self.staff, role="STAFF")
        self.site = Property.objects.create(
            name="Lake Court", landlord=Landlord.objects.create(full_name="Owner")
        )
        self.unit = Unit.objects.create(
            property=self.site, unit_number="B12", monthly_rent=500000, status="OCCUPIED"
        )
        self.today = timezone.localdate()
        self.lease = Tenancy.objects.create(
            unit=self.unit,
            tenant=Tenant.objects.create(full_name="Rose Namutebi"),
            monthly_rent=500000,
            deposit_amount=500000,
            start_date=self.today,
        )
        deposit(self.owner, self.lease, "RECEIPT", 500000, "SEC-100", "Initial deposit")
        PortalAccount.objects.create(user=self.tenant, tenancy=self.lease, must_change=False)
        self.url = reverse("inspection", args=[self.lease.pk])
        self.client.force_login(self.owner)

    def post(self, action, **data):
        return self.client.post(self.url, dict(action=action, **data))

    def notice(self, days=0):
        self.post("notice", intended_date=self.today + timedelta(days=days))
        self.notice_id = self.lease.vacate_notices.get(withdrawn=False).pk

    def inspect(self, stage="OUT", **changes):
        fields = {f"condition_{i}": "Good" for i in range(len(AREAS))}
        fields.update(changes)
        return self.post(
            "inspect",
            stage=stage,
            inspected_on=self.today,
            notice=getattr(self, "notice_id", ""),
            **fields,
        )

    def sign(self, report):
        self.client.force_login(self.tenant)
        self.post("sign", tenant_name="Rose Namutebi", confirmed="yes", report=report.pk)
        self.client.force_login(self.owner)
        self.post("approve", representative="Owner", confirmed="yes", report=report.pk)
        report.refresh_from_db()
        self.assertIsNotNone(report.approved_at)

    def test_full_refund_and_release(self):
        self.assertContains(self.client.get(reverse("inspection-list")), "Lake Court")
        self.assertContains(self.client.get(self.url), "Move-in checklist")
        self.inspect("IN", photo_0=picture())
        self.sign(Inspection.objects.get())
        self.client.force_login(self.tenant)
        self.notice()
        self.client.force_login(self.owner)
        self.inspect(photo_0=picture())
        report = Inspection.objects.get(stage="OUT")
        self.assertContains(self.client.get(self.url), "Condition comparison")
        self.sign(report)
        self.post("settle", report=report.pk, confirmed="yes", reference="SEC-101")
        self.post("settle", report=report.pk, confirmed="yes", reference="SEC-102")
        self.assertEqual(held(self.lease), 0)
        self.assertEqual(self.lease.deposits.get(kind="REFUND").amount, 500000)
        self.post("close", report=report.pk)
        self.unit.refresh_from_db()
        self.lease.refresh_from_db()
        self.assertEqual(self.unit.status, "VACANT")
        self.assertEqual(self.lease.status, "ENDED")
        self.assertContains(self.client.get(self.url), "Property clearance certificate")
        self.client.force_login(self.tenant)
        self.assertContains(self.client.get(self.url), "SEC-101")

    def test_partial_refund_and_atomic_duplicate_reference(self):
        self.notice()
        self.inspect(
            condition_0="Damaged",
            detail_0="Broken door",
            cost_0=100000,
            condition_1="Missing",
            detail_1="Pane missing",
            cost_1=50000,
        )
        report = Inspection.objects.get()
        self.assertEqual(report.refund, 350000)
        self.sign(report)
        self.post("settle", report=report.pk, confirmed="yes", reference="SEC-100")
        self.assertEqual(held(self.lease), 500000)
        self.post("settle", report=report.pk, confirmed="yes", reference="RF-200")
        self.assertEqual(self.lease.deposits.filter(kind="DEDUCTION").count(), 2)
        self.assertEqual(self.lease.deposits.get(kind="REFUND").amount, 350000)
        self.assertFalse(self.lease.payments.exists())

    def test_excess_and_future_date(self):
        self.notice(1)
        self.inspect(condition_0="Damaged", detail_0="Door", cost_0=700000)
        report = Inspection.objects.get()
        self.assertEqual(report.excess, 200000)
        self.sign(report)
        self.post("settle", report=report.pk, confirmed="yes")
        self.assertEqual(self.lease.deposits.get(kind="DEDUCTION").amount, 500000)
        self.assertFalse(self.lease.deposits.filter(kind="REFUND").exists())
        self.post("close", report=report.pk)
        self.unit.refresh_from_db()
        self.assertEqual(self.unit.status, "OCCUPIED")

    def test_permissions_and_photos(self):
        self.inspect("IN", photo_1=picture())
        photo = InspectionPhoto.objects.get()
        link = reverse("inspection-photo", args=[photo.pk])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(link).status_code, 404)
        PropertyAssignment.objects.create(property=self.site, staff=self.staff)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.post("approve", report=photo.inspection_id).status_code, 403)
        self.client.force_login(self.tenant)
        self.assertEqual(self.post("settle", report=photo.inspection_id).status_code, 403)
        self.assertEqual(self.inspect().status_code, 403)
        result = self.client.get(link)
        self.assertTrue(result.content.startswith(b"\xff\xd8"))
        self.assertIn("no-store", result["Cache-Control"])
        other = User.objects.create_user("another")
        unit = Unit.objects.create(property=self.site, unit_number="B13", monthly_rent=500000)
        lease = Tenancy.objects.create(
            tenant=Tenant.objects.create(full_name="Other"),
            unit=unit,
            start_date=self.today,
            monthly_rent=500000,
        )
        PortalAccount.objects.create(user=other, tenancy=lease, must_change=False)
        self.client.force_login(other)
        self.assertEqual(self.client.get(link).status_code, 404)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_no_bypass_or_stale_signatures(self):
        self.notice()
        self.inspect()
        report = Inspection.objects.get()
        self.post("settle", report=report.pk, confirmed="yes", reference="A")
        self.assertEqual(held(self.lease), 500000)
        for action in ("DEDUCTION", "REFUND", "EXIT"):
            with self.assertRaises(ValueError):
                adjust(
                    self.owner,
                    self.lease.pk,
                    dict(action=action, amount=500000, reference="A", reason="test"),
                )
        self.sign(report)
        self.post("revise", report=report.pk)
        self.inspect()
        self.post("settle", report=report.pk, confirmed="yes", reference="A")
        self.assertEqual(held(self.lease), 500000)
        self.assertIsNone(Inspection.objects.get(superseded=False).approved_at)

    def test_signed_paper_and_validation(self):
        self.notice()
        self.assertContains(self.inspect(cost_0=7000), "Describe the missing item")
        self.assertContains(
            self.inspect(photo_1=SimpleUploadedFile("f.png", b"garbage")), "Use a valid JPEG"
        )
        self.assertFalse(Inspection.objects.exists())
        self.inspect()
        report = Inspection.objects.get()
        data = dict(tenant_name="Rose Namutebi", confirmed="yes", report=report.pk)
        self.post("sign", **data)
        report.refresh_from_db()
        self.assertIsNone(report.signed_at)
        self.post("sign", signed_copy=picture(), **data)
        self.assertTrue(report.photos.filter(area="Signed copy").exists())

    def test_notice_queue_and_withdrawal(self):
        self.client.force_login(self.tenant)
        self.notice()
        self.client.force_login(self.owner)
        self.assertContains(self.client.get("/inbox/?category=vacating"), "Review clearance")
        self.assertNotContains(
            self.client.get(reverse("tenancy-statement", args=[self.lease.pk])), 'value="EXIT"'
        )
        self.post("withdraw", notice=self.notice_id)
        self.assertNotContains(self.client.get("/inbox/?category=vacating"), "Review clearance")
        self.assertTrue(self.lease.vacate_notices.get().withdrawn)
        self.assertEqual(held(self.lease), 500000)

    def test_staged_deployment_before_migration(self):
        from unittest.mock import patch
        from django.db import connection

        with patch.object(connection.introspection, "table_names", return_value=[]):
            self.assertEqual(self.client.get(self.url).status_code, 503)
            self.assertEqual(self.client.get("/inbox/").status_code, 200)
            self.assertEqual(
                self.client.get(reverse("tenancy-statement", args=[self.lease.pk])).status_code, 200
            )
        self.assertEqual(self.client.get(self.url).status_code, 200)
