from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from payments.forms import CashPaymentForm
from payments.services import find_tenancy_from_narrative, verify_and_allocate
from properties.models import Landlord, Property, Unit
from rent.periods import recover
from tenants.models import Tenancy
from tenants.notices import reminder_events
from tenants.workflow import adjust, held

from .services import coverage


class AdvanceTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_superuser("owner")
        self.client.force_login(self.manager)
        building = Property.objects.create(landlord=Landlord.objects.create(full_name="Owner"), name="Hill")
        self.unit = Unit.objects.create(property=building, unit_number="A1", monthly_rent=500000)
        self.start = date(timezone.localdate().year + 1, 1, 1)
        self.data = dict(full_name="Tenant", phone="0770000001", unit=self.unit.pk,
                         start_date=self.start.isoformat(), monthly_rent=500000,
                         billing_mode="ADVANCE", advance_months=4, initial_cash=2000000,
                         deposit_amount=500000, deposit_cash=500000, deposit_ref="DEP1",
                         grace_days=0, daily_late_fee=0, confirm="on")

    def onboard(self, **changes):
        response = self.client.post(reverse("tenant-create"), {**self.data, **changes})
        if response.status_code != 302:
            self.fail(str(response.context["form"].errors))
        return Tenancy.objects.get()

    def verify(self, lease):
        return verify_and_allocate(lease.payments.get(), self.manager)

    def test_four_months_and_automatic_activation(self):
        lease = self.onboard()
        self.assertEqual(lease.status, "PENDING")
        self.assertEqual(held(lease), 500000)
        self.assertEqual(coverage(lease)["credit"], 0)
        self.assertEqual(find_tenancy_from_narrative(lease.payment_reference), lease)
        self.assertIn(lease, CashPaymentForm(properties=Property.objects.all()).fields["tenancy"].queryset)
        self.verify(lease)
        self.assertEqual(coverage(lease)["credit"], 2000000)
        self.assertEqual(coverage(lease)["through"], self.start.replace(month=4, day=30))
        self.assertFalse(lease.rent_charges.exists())
        recover(self.start)
        lease.refresh_from_db()
        self.assertEqual(lease.status, "ACTIVE")
        self.assertEqual(coverage(lease)["credit"], 1500000)
        self.assertFalse(list(reminder_events(lease, self.start.replace(month=2))))
        self.assertTrue(list(reminder_events(lease, self.start.replace(month=4, day=24))))
        recover(self.start.replace(month=5))
        recover(self.start.replace(month=5))
        self.assertEqual(lease.rent_charges.count(), 5)
        self.assertEqual(sum(b.balance for b in lease.rent_charges.all()), 500000)
        self.assertEqual(held(lease), 500000)

    def test_partial_and_excess(self):
        lease = self.onboard(initial_cash=700000, advance_months=3)
        self.verify(lease)
        result = coverage(lease)
        self.assertEqual(result["remaining"], 300000)
        self.assertEqual(result["rent_gap"], 800000)
        self.assertEqual(result["due"], self.start.replace(month=2))
        self.assertContains(self.client.get(reverse("tenancy-statement", args=[lease.pk])), "300,000")
        self.assertContains(self.client.get(reverse("payment-receipt", args=[lease.payments.get().pk])), "300,000")

    def test_duplicate_booking_blocked(self):
        self.onboard()
        response = self.client.post(reverse("tenant-create"), self.data)
        self.assertIn("unit", response.context["form"].errors)
        self.assertEqual(Tenancy.objects.count(), 1)

    def test_custom_first_period(self):
        lease = self.onboard(first_amount=250000, due_day=15, initial_cash=1250000, advance_months=3)
        self.verify(lease)
        self.assertEqual(lease.move_in.rent_target, 1250000)
        self.assertEqual(coverage(lease)["through"], self.start.replace(month=4, day=14))

    def test_fee_and_refund_limits(self):
        lease = self.onboard(fee=50000, fee_label="Keys", deposit_cash="")
        p = self.verify(lease)
        parameters = dict(action="FEE", reason="Keys", reference="KEY-1", amount="50000")
        adjust(self.manager, lease.pk, parameters)
        self.assertEqual(coverage(lease)["credit"], 2000000)
        with self.assertRaises(ValueError):
            adjust(self.manager, lease.pk, {**parameters, "reference":"KEY-2"})
        refund = dict(action="RENT_REFUND", reason="Cancelled", target=p.pk, reference="TX1", amount="2000000")
        with self.assertRaises(ValueError):
            adjust(self.manager, lease.pk, refund)
        adjust(self.manager, lease.pk, dict(action="CANCEL", reason="Cancelled"))
        with self.assertRaises(PermissionDenied):
            adjust(User.objects.create_user("other"), lease.pk, refund)
        adjust(self.manager, lease.pk, refund)
        self.assertEqual(p.unallocated_amount, 0)
        with self.assertRaises(ValueError):
            adjust(self.manager, lease.pk, {**refund, "reference":"TX2"})
        with self.assertRaises(ValueError):
            adjust(self.manager, lease.pk, dict(action="REVERSE", target=p.pk, reason="Test"))

    def test_early_exit_keeps_current_rent_and_refunds_unused_credit(self):
        lease = self.onboard(start_date=timezone.localdate().isoformat(), deposit_cash="")
        p = self.verify(lease)
        adjust(self.manager, lease.pk, dict(action="EXIT", reason="Moved out"))
        self.assertEqual(p.unallocated_amount, 1500000)
        adjust(self.manager, lease.pk, dict(action="RENT_REFUND", amount="1500000", target=p.pk, reason="Unused", reference="RF"))
        self.assertEqual(p.unallocated_amount, 0)
        self.assertEqual(p.allocated_amount, 500000)

    def test_scheduled_mobile_request_cannot_exceed_target(self):
        from payments.mobile import start
        lease = self.onboard(initial_cash="")
        with patch("payments.mobile.provider") as gateway:
            data = dict(amount=2000001, phone="0770000001", network="MTN")
            with self.assertRaises(ValueError):
                start(lease, data)
            request = start(lease, {**data, "amount": 2000000})
            gateway.return_value.collect.assert_called_once_with(request)
            self.assertEqual(coverage(lease)["credit"], 0)

    def test_cancel_releases_reservation_and_blocks_new_cash(self):
        lease = self.onboard(initial_cash="", deposit_cash="")
        adjust(self.manager, lease.pk, dict(action="CANCEL", reason="Change of plan"))
        self.assertNotIn(lease, CashPaymentForm(properties=Property.objects.all()).fields["tenancy"].queryset)
        result = self.client.post(reverse("tenant-create"), {**self.data, "start_date":timezone.localdate().isoformat()})
        self.assertEqual(result.status_code, 302)

    def test_unconfirmed_legacy_tenancy_rejected(self):
        from payments.services import record_cash_payment
        lease = self.onboard(initial_cash="")
        lease.move_in.delete()
        lease = Tenancy.objects.get(pk=lease.pk)
        with self.assertRaises(ValueError):
            record_cash_payment(lease, 500000, timezone.now(), self.manager)

    def test_payment_dates_and_change_of_rate(self):
        from rent.periods import snapshot
        lease = self.onboard()
        self.verify(lease)
        snapshot(lease, self.start.replace(month=3), 600000)
        result = coverage(lease)
        self.assertEqual(result["through"], self.start.replace(month=3, day=31))
        self.assertEqual(result["remaining"], 200000)

    def test_portal_shows_verified_coverage_only(self):
        from tenants.models import PortalAccount
        lease = self.onboard()
        user = User.objects.create_user("first_tenant")
        PortalAccount.objects.create(tenancy=lease, user=user, must_change=False)
        self.client.force_login(user)
        self.assertContains(self.client.get(reverse("portal")), "No full period covered")
        self.verify(lease)
        response = self.client.get(reverse("portal"))
        self.assertContains(response, "30 Apr")
        self.assertNotContains(response, "Record fee received")
