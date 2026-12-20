from io import BytesIO

from PIL import Image
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from tenants.models import Tenant, Tenancy
from .models import Landlord, PortfolioPhoto, Property, PropertyAssignment, Unit


def picture(color="navy"):
    stream = BytesIO()
    image = Image.new("RGB", (1800, 950), color)
    exif = Image.Exif()
    exif[270] = "sensitive location"
    image.save(stream, "JPEG", exif=exif)
    return SimpleUploadedFile("photo.jpg", stream.getvalue(), "image/jpeg")


class GalleryTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create(username="manager", is_superuser=True)
        self.staff = User.objects.create(username="staff")
        StaffProfile.objects.create(user=self.staff, role="STAFF")
        self.building = Property.objects.create(
            landlord=Landlord.objects.create(full_name="Private Owner"), name="Hill Court",
            address="Private address"
        )
        self.unit = Unit.objects.create(property=self.building, unit_number="A11", monthly_rent=300000,
                                        notes="Private note")
        self.client.force_login(self.manager)
        self.gallery = reverse("portfolio-gallery", args=["unit", self.unit.pk])
        self.listing = reverse("vacancy", args=[self.unit.pk])
        self.client.post(self.gallery, dict(action="upload", pictures=[picture(), picture("green")]))
        self.cover, self.other = self.unit.photos.all()

    def modify(self, photo, action, **fields):
        return self.client.post(self.gallery, dict(photo=photo.pk, version=photo.updated_at.isoformat(),
                                                    action=action, **fields))

    def test_multiupload_and_covers(self):
        self.assertTrue(self.cover.cover)
        self.assertFalse(self.other.cover)
        self.assertEqual(self.cover.uploaded_by, self.manager)
        for data, limit in [(self.cover.jpeg, 1440), (self.cover.thumbnail, 480)]:
            image = Image.open(BytesIO(data))
            self.assertLessEqual(image.width, limit)
            self.assertFalse(image.getexif())
        self.modify(self.other, "cover")
        self.other.refresh_from_db()
        self.assertTrue(self.other.cover)
        self.modify(self.other, "delete")
        self.assertEqual(self.unit.photos.count(), 2)
        self.modify(self.other, "delete", confirm="yes")
        self.assertTrue(self.unit.photos.get().cover)
        for path in (self.gallery, "/properties/", "/properties/?view=grid"):
            self.assertContains(self.client.get(path), "A11")

    def test_private_and_scoped(self):
        url = reverse("portfolio-image", args=[self.cover.pk, "full"])
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(self.gallery).status_code, 404)
        PropertyAssignment.objects.create(property=self.building, staff=self.staff)
        response = self.client.get(url)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(self.modify(self.cover, "approve").status_code, 403)
        self.assertEqual(self.client.get(self.listing).status_code, 403)
        self.assertNotContains(self.client.get(self.gallery), "Manage photo")

    def test_upload_from_editor_fails_atomically(self):
        url = reverse("property-create")
        fields = dict(name="New", address="Street", status="ACTIVE", landlord=self.building.landlord_id)
        self.client.post(url, dict(fields, pictures=[picture(), SimpleUploadedFile("bad.jpg", b"bad")]))
        self.assertFalse(Property.objects.filter(name="New").exists())
        response = self.client.post(url, dict(fields, camera=picture(), category="exterior"))
        self.assertEqual(response.status_code, 302)
        photo = Property.objects.get(name="New").photos.get()
        self.assertEqual(photo.category, "exterior")
        self.assertFalse(photo.approved)
        self.assertEqual(self.modify(photo, "approve").status_code, 404)
        self.client.post(reverse("unit-create"), dict(property=self.building.pk, unit_number="B12",
                                                     monthly_rent=400000, status="VACANT", pictures=picture()))
        self.assertTrue(Unit.objects.get(unit_number="B12").photos.get().cover)

    def test_listing_approval_and_replacement(self):
        self.modify(self.cover, "approve")
        self.cover.refresh_from_db()
        data = dict(location="Kampala", amenities="Parking", contact="Property office",
                    selected=[self.cover.pk])
        response = self.client.post(self.listing, data)
        self.assertContains(response, "Open WhatsApp draft")
        self.assertContains(response, 'name="selected"')
        for text in ("Private Owner", "Private address", "Private note"):
            self.assertNotContains(response, text)
        pdf = self.client.post(self.listing, dict(data, action="pdf"))
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertIn(b"/Image", pdf.content)
        self.modify(self.cover, "replace", pictures=picture("yellow"))
        self.assertFalse(self.unit.photos.get(cover=True).approved)
        response = self.client.post(self.listing, dict(data, action="pdf"))
        self.assertContains(response, "Check your selection")
        self.assertNotEqual(response["Content-Type"], "application/pdf")

    def test_unavailable_unit(self):
        Tenancy.objects.create(tenant=Tenant.objects.create(full_name="Resident"), unit=self.unit,
                               monthly_rent=300000, start_date=timezone.localdate(), status="PENDING")
        self.assertEqual(self.client.get(self.listing).status_code, 404)
        self.assertNotContains(self.client.get(self.gallery), "Create vacancy listing")

    def test_building_gallery_and_listing_scope(self):
        address = reverse("portfolio-gallery", args=["property", self.building.pk])
        self.client.post(address, dict(action="upload", camera=picture(), category="exterior"))
        building_photo = self.building.photos.get()
        self.client.post(address, dict(photo=building_photo.pk, action="approve",
                                       version=building_photo.updated_at.isoformat()))
        response = self.client.get(self.listing)
        self.assertContains(response, "Exterior")
        other = Unit.objects.create(property=self.building, unit_number="C", monthly_rent=20)
        unrelated = other.photos.create(jpeg=b"hidden", thumbnail=b"hidden", approved=True,
                                        uploaded_by=self.manager)
        response = self.client.post(self.listing, dict(action="pdf", selected=[unrelated.pk],
                                                     location="Town", contact="Office"))
        self.assertContains(response, "Check your selection")
        self.assertNotEqual(response["Content-Type"], "application/pdf")

    def test_grid_excludes_pending_income(self):
        from payments.models import Payment, PaymentAllocation
        from rent.models import RentCharge

        today = timezone.localdate()
        self.unit.status = "OCCUPIED"
        self.unit.save()
        lease = Tenancy.objects.create(tenant=Tenant.objects.create(full_name="Resident"), unit=self.unit,
                                      monthly_rent=300000, start_date=today)
        charge = RentCharge.objects.create(tenancy=lease, billing_month=today.replace(day=1),
                                          amount=300000, due_date=today, period_start=today, period_end=today)
        for status in ("VERIFIED", "PENDING"):
            payment = Payment.objects.create(tenancy=lease, payment_date=timezone.now(),
                                             amount=100000, status=status)
            PaymentAllocation.objects.create(payment=payment, rent_charge=charge, allocated_amount=100000)
        site = self.client.get("/properties/?view=grid").context["properties"][0]
        self.assertEqual((site.received, site.rate, site.vacant), (100000, 100, 0))

    def test_stale_approval_and_batch_limit(self):
        self.modify(self.cover, "replace", pictures=picture("red"))
        self.modify(self.cover, "approve")
        self.assertFalse(self.unit.photos.get(cover=True).approved)
        self.client.post(self.gallery, dict(action="upload", pictures=[picture() for _ in range(9)]))
        self.assertEqual(self.unit.photos.count(), 2)
