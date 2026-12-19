from datetime import date
from decimal import Decimal
from uuid import uuid4
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from accounts.models import StaffProfile
from properties.models import Landlord, Property, Unit, PropertyAssignment
from tenants.models import Tenant, Tenancy
from payments.models import Payment, CashSubmission, CashHandover, CashHandoverItem, CashBankDeposit, BankTransaction
from payments.services import match_transaction, auto_match_transaction

class CashIntegrityTests(TestCase):
    def setUp(self):
        self.collector = User.objects.create_user("cash-collector")
        self.manager = User.objects.create_user("cash-manager")
        self.reviewer = User.objects.create_user("cash-reviewer")
        for user, role in [(self.collector,"COLLECTOR"),(self.manager,"MANAGER"),(self.reviewer,"MANAGER")]:
            StaffProfile.objects.create(user=user,role=role)
        owner = Landlord.objects.create(full_name="Owner")
        site = Property.objects.create(landlord=owner,name="Assigned",address="Kampala")
        other = Property.objects.create(landlord=owner,name="Other",address="Kampala")
        tenant = Tenant.objects.create(full_name="Tenant")
        self.leases = []
        for property in [site,other]:
            unit = Unit.objects.create(property=property,unit_number="1",monthly_rent=100,status="OCCUPIED")
            self.leases.append(Tenancy.objects.create(tenant=tenant,unit=unit,start_date=date(2026,1,1),monthly_rent=100,status="ACTIVE"))
        PropertyAssignment.objects.create(property=site,staff=self.collector)
        self.client.force_login(self.collector)
        self.payload = {"owner":str(self.collector.pk),"submission":str(uuid4()),"tenancy":self.leases[0].pk,"amount":"100.00","payment_date":timezone.localtime().strftime("%Y-%m-%dT%H:%M")}

    def sync(self, **changes):
        return self.client.post(reverse("cash-sync"),{**self.payload,**changes})

    def test_retry_creates_exactly_one_payment(self):
        first = self.sync()
        self.assertEqual(first.status_code,201)
        second = self.sync()
        self.assertEqual(second.status_code,200)
        self.assertEqual(first.json()["receipt"],second.json()["receipt"])
        self.assertEqual(Payment.objects.count(),1)
        self.assertEqual(CashSubmission.objects.count(),1)
        self.assertEqual(Payment.objects.get().status,"PENDING")

    def test_changed_amount_is_conflict(self):
        self.assertEqual(self.sync().status_code,201)
        self.assertEqual(self.sync(amount="200.00").status_code,409)
        self.assertEqual(Payment.objects.get().amount,Decimal("100"))

    def test_wrong_owner_and_unassigned_property(self):
        self.assertEqual(self.sync(owner=str(self.manager.pk)).status_code,403)
        self.assertEqual(self.sync(tenancy=self.leases[1].pk).status_code,400)
        self.assertFalse(Payment.objects.exists())

    def test_handover_retry_does_not_duplicate_cash(self):
        self.assertEqual(self.sync().status_code,201)
        payment = Payment.objects.get()
        payload = {"receipt":[payment.pk],"amount":"100"}
        for _ in range(2):
            self.client.post(reverse("cash-handover-submit"),payload)
        self.assertEqual(CashHandover.objects.count(),1)
        self.assertEqual(CashHandoverItem.objects.count(),1)
        self.assertEqual(CashHandover.objects.get().expected,Decimal("100"))

    def test_deposit_reconciliation_does_not_create_rent_payment(self):
        h = CashHandover.objects.create(collector=self.collector,expected=100,declared=100,counted=100,received_at=timezone.now(),received_by=self.manager)
        self.client.force_login(self.manager)
        self.client.post(reverse("cash-deposit",args=[h.pk]),{"reference":"DEP-1"})
        d = CashBankDeposit.objects.get(handover=h)
        bank = BankTransaction.objects.create(bank_reference="DEP-1",amount=100,transaction_date=timezone.now(),narrative=self.leases[0].payment_reference)
        self.assertIsNone(auto_match_transaction(bank))
        with self.assertRaises(ValueError):
            match_transaction(bank,self.leases[0],self.manager)
        self.client.force_login(self.reviewer)
        self.client.post(reverse("cash-deposit-reconcile",args=[d.pk]))
        d.refresh_from_db()
        bank.refresh_from_db()
        self.assertEqual(d.bank_transaction_id,bank.pk)
        self.assertEqual(bank.reconciliation_status,"RECONCILED")
        self.assertFalse(Payment.objects.exists())
