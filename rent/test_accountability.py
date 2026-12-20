from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase
from django.utils import timezone

from accounts.models import StaffProfile
from payments.models import Payment, PaymentAllocation
from properties.models import Landlord, Property, PropertyAssignment, Unit
from tenants.models import Tenant, Tenancy, PortalAccount
from tenants.notices import reminders
from .accountability import refresh, open_cases
from .models import CollectionCase, RentCharge


class CollectionTests(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.manager = User.objects.create(username="manager", is_superuser=True)
        self.collector = self.add_collector("John")
        self.tenant = User.objects.create(username="resident")
        self.site = Property.objects.create(name="North", landlord=Landlord.objects.create(full_name="Owner"))
        PropertyAssignment.objects.create(staff=self.collector, property=self.site)
        self.lease = Tenancy.objects.create(
            unit=Unit.objects.create(property=self.site, unit_number="B4", monthly_rent=500000, status="OCCUPIED"),
            tenant=Tenant.objects.create(full_name="Resident"), monthly_rent=500000,
            start_date=self.today - timedelta(days=40)
        )
        PortalAccount.objects.create(user=self.tenant, tenancy=self.lease, must_change=False)
        due = self.today - timedelta(days=6)
        self.bill = RentCharge.objects.create(
            tenancy=self.lease, billing_month=due.replace(day=1), period_start=due,
            period_end=due + timedelta(days=29), amount=500000, due_date=due, grace_days_snapshot=5
        )

    def add_collector(self, name):
        user = User.objects.create(username=name)
        StaffProfile.objects.create(user=user, role="COLLECTOR")
        return user

    def post(self, user, action, **fields):
        self.client.force_login(user)
        case = CollectionCase.objects.get()
        return self.client.post("/follow-up/", dict(case=case.pk, version=case.updated_at.isoformat(),
                                                    action=action, **fields))

    def test_calendar_and_inbox(self):
        refresh(self.bill.grace_deadline)
        self.assertFalse(CollectionCase.objects.exists())
        refresh()
        refresh()
        reminders()
        reminders()
        self.assertEqual(self.tenant.rental_notices.filter(message__contains="Already paid").count(), 1)
        case = CollectionCase.objects.get()
        self.assertEqual(case.collector, self.collector)
        self.assertFalse(case.escalated)
        for user in (self.collector, self.manager, self.tenant):
            self.client.force_login(user)
            self.assertContains(self.client.get("/follow-up/"), "B4")
            self.assertEqual(self.client.get("/inbox/").status_code, 200)
        refresh(self.today + timedelta(days=1))
        case.refresh_from_db()
        self.assertTrue(case.escalated)
        self.client.force_login(self.manager)
        self.assertContains(self.client.get("/inbox/?category=escalations"), "B4")

    def test_assignments_and_promises(self):
        other = self.add_collector("Moses")
        PropertyAssignment.objects.create(staff=other, property=self.site)
        refresh()
        self.assertIsNone(CollectionCase.objects.get().collector)
        self.assertEqual(self.post(self.manager, "assign", collector=self.collector.pk).status_code, 302)
        self.assertEqual(self.post(other, "unpaid", note="secret").status_code, 403)
        self.assertNotContains(self.client.get("/follow-up/"), "B4")
        self.assertEqual(self.post(self.collector, "unpaid").status_code, 400)
        self.assertEqual(self.post(self.collector, "promise", revisit=self.today, note="later").status_code, 400)
        self.assertEqual(self.post(self.collector, "promise", revisit=self.today+timedelta(days=1), note="tomorrow").status_code, 302)
        self.assertNotContains(self.client.get("/inbox/?category=followup"), "B4")
        self.assertEqual(self.post(self.collector, "assign", collector=other.pk).status_code, 403)
        self.assertEqual(self.post(self.collector, "paid", note="fake").status_code, 403)
        self.assertFalse(Payment.objects.exists())
        PropertyAssignment.objects.filter(staff=self.collector).delete()
        self.assertEqual(self.post(self.collector, "unpaid", note="denied").status_code, 403)
        refresh()
        self.assertEqual(CollectionCase.objects.get().collector, other)

    def test_dispute_is_private_and_preserves_balance(self):
        refresh()
        self.assertEqual(self.post(self.tenant, "report", amount=500000, paid_on=self.today, note="private proof").status_code, 302)
        self.assertEqual(self.bill.balance, 500000)
        self.assertFalse(Payment.objects.exists())
        self.assertEqual(self.post(self.collector, "resolve", note="ignore").status_code, 403)
        self.assertNotContains(self.client.get("/follow-up/"), "private proof")
        self.client.force_login(self.manager)
        self.assertContains(self.client.get("/follow-up/"), "private proof")
        self.assertContains(self.client.get("/inbox/?category=disputes"), "B4")
        self.assertEqual(self.post(self.manager, "resolve", note="Checked with bank").status_code, 302)
        self.assertFalse(CollectionCase.objects.get().disputed)
        self.assertEqual(open_cases().get().remaining, 500000)

    def test_pending_partial_retired_and_full(self):
        refresh()
        p = Payment.objects.create(tenancy=self.lease, amount=500000, method="CASH")
        self.assertTrue(open_cases().get().pending)
        p.status = "VERIFIED"
        p.save()
        line = PaymentAllocation.objects.create(payment=p, rent_charge=self.bill, allocated_amount=250000)
        self.assertEqual(open_cases().get().remaining, 250000)
        self.client.force_login(self.manager)
        self.assertEqual(self.client.get("/follow-up/").context["summary"][0]["recorded"], 250000)
        line.retired_at = timezone.now()
        line.save()
        self.assertEqual(open_cases().get().remaining, 500000)
        PaymentAllocation.objects.create(payment=p, rent_charge=self.bill, allocated_amount=500000)
        self.assertFalse(open_cases().exists())
        refresh()
        self.assertTrue(CollectionCase.objects.get().closed)

    def test_promise_reappears_even_if_already_escalated(self):
        tomorrow = self.today + timedelta(days=1)
        refresh(tomorrow)
        self.post(self.collector, "promise", note="agreed", revisit=tomorrow)
        refresh(tomorrow)
        refresh(tomorrow)
        case = CollectionCase.objects.get()
        self.assertEqual(case.outcome, "")
        self.assertEqual(case.events.filter(action="Follow-up due").count(), 1)
        self.assertContains(self.client.get("/inbox/?category=followup"), "B4")

    def test_other_tenant_cannot_read_or_submit(self):
        refresh()
        other = User.objects.create(username="unrelated")
        unit = Unit.objects.create(property=self.site, unit_number="B5", monthly_rent=500000)
        lease = Tenancy.objects.create(unit=unit, tenant=self.lease.tenant,
                                       monthly_rent=500000, start_date=self.today)
        PortalAccount.objects.create(user=other, tenancy=lease, must_change=False)
        self.assertEqual(self.post(other, "report", amount=500000, paid_on=self.today, note="fake").status_code, 403)
        self.assertNotContains(self.client.get("/follow-up/"), "B4")
        self.assertFalse(CollectionCase.objects.get().disputed)
