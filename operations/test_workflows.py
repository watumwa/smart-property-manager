from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.utils import timezone

from payments.models import CollectionAttempt, Payment
from payments.tasks import check_mobile
from properties.models import Landlord, Property, PropertyAssignment, Unit
from rent.services import generate_charge_for_tenancy
from tenants.models import PortalAccount, ReminderSMS, Tenancy, Tenant
from tenants.notices import reminders
from tenants.tasks import deliver_reminders, dispatch

from .models import Expense, MaintenanceRequest, UtilityBill


class Workflows(TestCase):
    def setUp(self):
        self.manager = User.objects.create(username="manager", is_superuser=True)
        self.reviewer = User.objects.create(username="reviewer", is_superuser=True)
        self.staff = User.objects.create(username="staff")
        self.site = Property.objects.create(
            name="Maple", landlord=Landlord.objects.create(full_name="Owner")
        )
        self.unit = Unit.objects.create(
            property=self.site, unit_number="A", monthly_rent=100000, status="OCCUPIED"
        )
        self.day = timezone.localdate()
        self.lease = Tenancy.objects.create(
            unit=self.unit,
            tenant=Tenant.objects.create(
                full_name="Tenant", phone="0770000000", email="test@example.org"
            ),
            start_date=self.day,
            monthly_rent=100000,
        )
        generate_charge_for_tenancy(self.lease, self.day)
        self.user = User.objects.create(username="tenant")
        self.account = PortalAccount.objects.create(
            user=self.user, tenancy=self.lease, must_change=False
        )
        self.client.force_login(self.manager)
        self.bill = dict(
            property=self.site.pk,
            unit=self.unit.pk,
            billing_period=self.day,
            due_date=self.day,
            utility_type="WATER",
            amount=12345,
            payer="LANDLORD",
        )

    def act(self, kind, row, status, code=302, **kwargs):
        res = self.client.post(
            f"/operations/{kind}/{row.pk}/status/", dict(status=status, **kwargs)
        )
        self.assertEqual(res.status_code, code)
        row.refresh_from_db()

    def test_landlord_cost(self):
        for name in ("expenses", "utilities", "maintenance"):
            for suffix in ("", "new/"):
                self.assertEqual(
                    self.client.get(f"/operations/{name}/{suffix}").status_code, 200
                )
        self.client.post("/operations/utilities/new/", self.bill)
        bill = UtilityBill.objects.get()
        self.act("utilities", bill, "SUBMIT")
        self.act("utilities", bill, "SUBMIT", 403)
        expense = Expense.objects.get()
        self.assertContains(self.client.get("/operations/expenses/"), "Water")
        self.act("expenses", expense, "PAID", 403)
        self.act("expenses", expense, "APPROVED", 403)
        self.client.force_login(self.reviewer)
        self.act("expenses", expense, "APPROVED")
        self.act("expenses", expense, "PAID")
        self.assertEqual(expense.status, "APPROVED")
        self.act("expenses", expense, "PAID", reference="receipt-123")
        bill.refresh_from_db()
        self.assertEqual(bill.status, "PAID")
        self.assertEqual(bill.reference, "receipt-123")
        self.act("utilities", bill, "CANCELLED", 403)

    def test_tenant_bills(self):
        url = "/operations/utilities/new/"
        self.bill.update(payer="TENANT")
        self.client.post(url, self.bill)
        self.assertFalse(UtilityBill.objects.exists())
        self.bill.update(tenancy=self.lease.pk)
        for _ in range(2):
            self.client.post(url, self.bill)
        bill = UtilityBill.objects.get()
        self.assertContains(
            self.client.get("/operations/utilities/"), "Record settlement"
        )
        self.act("utilities", bill, "PAID", reference="x")
        self.assertFalse(Expense.objects.exists())
        self.client.force_login(self.user)
        self.assertContains(self.client.get("/portal/"), "12,345")
        self.assertEqual(self.client.get("/operations/utilities/").status_code, 403)
        self.assertEqual(self.lease.rent_charges.get().balance, 100000)

    def test_scoping(self):
        self.client.force_login(self.staff)
        data = dict(
            property=self.site.pk,
            amount=500,
            category="Gardening",
            description="Flowers",
            incurred_on=self.day,
        )
        self.client.post("/operations/expenses/new/", data)
        self.assertFalse(Expense.objects.exists())
        assignment = PropertyAssignment.objects.create(
            property=self.site, staff=self.staff
        )
        self.client.post("/operations/expenses/new/", data)
        expense = Expense.objects.get()
        self.act("expenses", expense, "APPROVED", 403)
        assignment.delete()
        self.assertNotContains(self.client.get("/operations/expenses/"), "Flowers")

    def test_repair(self):
        PropertyAssignment.objects.create(property=self.site, staff=self.staff)
        data = dict(
            property=self.site.pk,
            unit=self.unit.pk,
            priority="URGENT",
            description="Door",
            assigned_to=self.staff.pk,
        )
        self.client.post("/operations/maintenance/new/", data)
        row = MaintenanceRequest.objects.get()
        self.act("maintenance", row, "IN_PROGRESS")
        self.act("maintenance", row, "COMPLETED", 403)
        self.client.post(
            f"/operations/maintenance/{row.pk}/edit/", dict(data, actual_cost=600)
        )
        self.act("maintenance", row, "COMPLETED")
        self.act("maintenance", row, "SUBMIT")
        self.assertEqual(Expense.objects.get().amount, 600)
        self.act("maintenance", row, "CANCELLED", 403)

    @override_settings(
        SMS_ENABLED=True,
        TWILIO_ACCOUNT_SID="AC" + "a" * 32,
        TWILIO_AUTH_TOKEN="mock",
        TWILIO_FROM="Mock",
    )
    @patch("tenants.tasks.send")
    def test_sms(self, send):
        self.client.force_login(self.user)
        self.client.post("/portal/sms/", dict(action="enable", phone="+256770000000"))
        reminders()
        reminders()
        item = ReminderSMS.objects.get()
        send.return_value = dict(sid="SM" + "a" * 32, status="delivered")
        dispatch(item.pk, self.day)
        dispatch(item.pk, self.day)
        send.assert_called_once()
        with patch(
            "tenants.tasks.timezone.localtime",
            return_value=timezone.localtime().replace(hour=9),
        ):
            deliver_reminders()
        item.refresh_from_db()
        self.assertEqual(item.status, "DELIVERED")
        self.client.post("/portal/sms/", dict(action="disable"))
        self.account.refresh_from_db()
        self.assertFalse(self.account.sms_phone)

    @override_settings(
        RENT_PROVIDER="payments.flutterwave.Flutterwave",
        RENT_MERCHANT="123",
        FLW_SECRET_KEY="mock",
    )
    @patch("payments.flutterwave.send")
    def test_mobile(self, send):
        self.client.force_login(self.user)
        send.side_effect = ConnectionError()
        self.client.post(
            "/portal/pay/", dict(amount=5000, network="MTN", phone="0770000000")
        )
        attempt = CollectionAttempt.objects.get()
        self.assertIn(str(attempt.reference), send.call_args.args[-1])
        self.assertFalse(Payment.objects.exists())
        send.side_effect = None
        data = dict(
            id=1234,
            amount=5000,
            status="successful",
            account_id=123,
            currency="UGX",
            tx_ref=str(attempt.reference),
            created_at=timezone.now().isoformat(),
        )
        send.return_value = dict(status="success", data=data)
        check_mobile()
        check_mobile()
        self.assertEqual(Payment.objects.get().amount, 5000)

    @override_settings(
        RENT_PROVIDER="payments.flutterwave.Flutterwave",
        RENT_MERCHANT="123",
        FLW_SECRET_KEY="mock",
    )
    @patch("payments.flutterwave.send")
    def test_stale_review(self, send):
        item = self.lease.attempts.create(amount=500, network="MTN", phone="0770000000")
        CollectionAttempt.objects.update(created_at=timezone.now() - timedelta(days=2))
        send.return_value = {}
        check_mobile()
        self.assertContains(self.client.get("/inbox/"), "Recheck with provider")
        send.return_value = dict(
            status="success",
            data=dict(status="failed", account_id=123, tx_ref=str(item.reference)),
        )
        self.client.post(f"/inbox/mobile/{item.pk}/")
        item.refresh_from_db()
        self.assertEqual(item.status, "FAILED")
        self.assertFalse(Payment.objects.exists())

    @override_settings(
        SMS_ENABLED=True,
        TWILIO_ACCOUNT_SID="AC" + "a" * 32,
        TWILIO_AUTH_TOKEN="mock",
        TWILIO_FROM="Mock",
    )
    @patch("tenants.tasks.send")
    def test_changed_number_suppresses_sms(self, send):
        self.account.sms_phone = "+256770000000"
        self.account.save()
        reminders()
        item = ReminderSMS.objects.get()
        Tenant.objects.update(phone="0780000000")
        dispatch(item.pk, self.day)
        item.refresh_from_db()
        self.assertEqual(item.status, "SUPPRESSED")
        send.assert_not_called()

    @override_settings(
        RENT_PROVIDER="payments.flutterwave.Flutterwave",
        RENT_MERCHANT="123",
        FLW_SECRET_KEY="mock",
    )
    @patch("payments.flutterwave.send")
    def test_mobile_recipient_and_merchant(self, send):
        self.client.force_login(self.user)
        self.client.post(
            "/portal/pay/", dict(amount=5000, network="MTN", phone="0780000000")
        )
        send.assert_not_called()
        send.return_value = dict(
            status="success",
            meta={
                "authorization": {"redirect": "https://checkout.flutterwave.com/auth"}
            },
        )
        res = self.client.post(
            "/portal/pay/", dict(amount=5000, network="MTN", phone="0770000000")
        )
        self.assertEqual(res.url, "https://checkout.flutterwave.com/auth")
        attempt = CollectionAttempt.objects.get()
        send.return_value = dict(
            status="success",
            data=dict(
                id=1234,
                amount=5000,
                status="successful",
                account_id=456,
                currency="UGX",
                tx_ref=str(attempt.reference),
                created_at=timezone.now().isoformat(),
            ),
        )
        check_mobile()
        attempt.refresh_from_db()
        self.assertEqual(attempt.status, "REVIEW")
        self.assertFalse(Payment.objects.exists())
