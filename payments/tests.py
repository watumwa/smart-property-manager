from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import StaffProfile
from payments.models import BankTransaction, Payment, PaymentAllocation
from payments.services import (
    allocate_available_credit,
    import_equity_statement,
    import_equity_statement_row,
    match_transaction,
    record_cash_payment,
    verify_and_allocate,
)
from properties.models import Landlord, Property, PropertyAssignment, Unit
from rent.models import LateFeeAssessment, RentCharge
from rent.services import assess_late_fees
from tenants.models import Tenant, Tenancy


class PaymentWorkflowTests(TestCase):
    def setUp(self):
        self.landlord = Landlord.objects.create(full_name="Test Landlord")
        self.property_one = Property.objects.create(
            landlord=self.landlord,
            name="North Court",
            address="Kampala",
        )
        self.property_two = Property.objects.create(
            landlord=self.landlord,
            name="South Court",
            address="Entebbe",
        )
        self.unit_one = Unit.objects.create(
            property=self.property_one,
            unit_number="A1",
            monthly_rent=Decimal("100.00"),
            status="OCCUPIED",
        )
        self.unit_two = Unit.objects.create(
            property=self.property_two,
            unit_number="B1",
            monthly_rent=Decimal("200.00"),
            status="OCCUPIED",
        )
        self.tenant = Tenant.objects.create(full_name="Alice Tenant")
        self.tenancy_one = Tenancy.objects.create(
            tenant=self.tenant,
            unit=self.unit_one,
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("100.00"),
            status="ACTIVE",
        )
        self.tenancy_two = Tenancy.objects.create(
            tenant=self.tenant,
            unit=self.unit_two,
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("200.00"),
            status="ACTIVE",
        )
        self.manager = User.objects.create_user("manager", password="password")
        StaffProfile.objects.create(user=self.manager, role="MANAGER")

    def create_charge(self, tenancy, amount, billing_month):
        return RentCharge.objects.create(
            tenancy=tenancy,
            billing_month=billing_month,
            amount=amount,
            due_date=billing_month.replace(day=5),
        )

    def create_matched_payment(self, tenancy, amount="100.00", reference="BANK-1"):
        bank_transaction = BankTransaction.objects.create(
            bank_reference=reference,
            transaction_date=timezone.now(),
            amount=Decimal(amount),
            narrative=f"Rent {tenancy.payment_reference}",
        )
        payment = match_transaction(bank_transaction, tenancy, self.manager)
        return bank_transaction, payment

    def test_bank_reference_stays_unique_but_cash_can_use_receipt_number(self):
        self.assertTrue(Payment._meta.get_field("bank_reference").unique)
        self.assertTrue(Payment._meta.get_field("bank_reference").null)

    def test_tenancy_gets_stable_payment_reference(self):
        self.assertEqual(
            self.tenancy_one.payment_reference,
            f"SPM-{self.tenancy_one.pk:06d}",
        )
        original_reference = self.tenancy_one.payment_reference
        self.tenancy_one.monthly_rent = Decimal("125.00")
        self.tenancy_one.save()
        self.assertEqual(self.tenancy_one.payment_reference, original_reference)

    def test_payment_cannot_be_verified_without_bank_transaction(self):
        payment = Payment.objects.create(
            tenancy=self.tenancy_one,
            amount=Decimal("100.00"),
            bank_reference="UNSUPPORTED-1",
        )

        with self.assertRaisesMessage(ValueError, "matched bank transaction"):
            verify_and_allocate(payment, self.manager)

        payment.refresh_from_db()
        self.assertEqual(payment.status, "PENDING")

    def test_verification_allocates_oldest_charges_for_one_tenancy_only(self):
        first_charge = self.create_charge(
            self.tenancy_one,
            Decimal("100.00"),
            date(2026, 1, 1),
        )
        second_charge = self.create_charge(
            self.tenancy_one,
            Decimal("100.00"),
            date(2026, 2, 1),
        )
        other_property_charge = self.create_charge(
            self.tenancy_two,
            Decimal("200.00"),
            date(2025, 12, 1),
        )
        bank_transaction, payment = self.create_matched_payment(
            self.tenancy_one,
            amount="150.00",
        )

        verify_and_allocate(payment, self.manager)

        payment.refresh_from_db()
        bank_transaction.refresh_from_db()
        first_charge.refresh_from_db()
        second_charge.refresh_from_db()
        other_property_charge.refresh_from_db()
        self.assertEqual(payment.status, "VERIFIED")
        self.assertEqual(bank_transaction.reconciliation_status, "RECONCILED")
        self.assertEqual(first_charge.amount_paid, Decimal("100.00"))
        self.assertEqual(second_charge.amount_paid, Decimal("50.00"))
        self.assertEqual(other_property_charge.amount_paid, Decimal("0.00"))

    def test_advance_credit_is_applied_to_a_later_charge(self):
        first_charge = self.create_charge(
            self.tenancy_one,
            Decimal("100.00"),
            date(2026, 1, 1),
        )
        _, payment = self.create_matched_payment(
            self.tenancy_one,
            amount="250.00",
        )
        verify_and_allocate(payment, self.manager)
        self.assertEqual(payment.unallocated_amount, Decimal("150.00"))

        later_charge = self.create_charge(
            self.tenancy_one,
            Decimal("100.00"),
            date(2026, 2, 1),
        )
        allocate_available_credit(self.tenancy_one)

        first_charge.refresh_from_db()
        later_charge.refresh_from_db()
        self.assertEqual(first_charge.status, "PAID")
        self.assertEqual(later_charge.status, "PAID")
        self.assertEqual(payment.unallocated_amount, Decimal("50.00"))

    def test_statement_import_auto_matches_exact_payment_reference(self):
        statement = SimpleUploadedFile(
            "statement.csv",
            (
                "reference,transaction_date,amount,narrative\n"
                "EQ-100,2026-12-18T09:30:00+03:00,100000,"
                f"Rent for {self.tenancy_one.payment_reference}\n"
            ).encode(),
            content_type="text/csv",
        )

        result = import_equity_statement(statement, self.manager)

        self.assertEqual(result["created"], 1)
        self.assertEqual(result["auto_matched"], 1)
        payment = Payment.objects.get(bank_reference="EQ-100")
        self.assertEqual(payment.tenancy, self.tenancy_one)
        self.assertEqual(payment.status, "PENDING")
        self.assertEqual(
            payment.bank_transaction.reconciliation_status,
            "MATCHED",
        )

    def test_identical_statement_row_is_idempotent(self):
        row = {
            "reference": "EQ-101",
            "transaction_date": "2026-12-18T09:30:00+03:00",
            "amount": "100000",
            "narrative": "Unknown tenant",
        }
        first, first_created = import_equity_statement_row(row)
        second, second_created = import_equity_statement_row(row)

        self.assertTrue(first_created)
        self.assertFalse(second_created)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(BankTransaction.objects.count(), 1)

    def test_duplicate_reference_with_changed_details_is_rejected(self):
        row = {
            "reference": "EQ-102",
            "transaction_date": "2026-12-18T09:30:00+03:00",
            "amount": "100000",
            "narrative": "Unknown tenant",
        }
        import_equity_statement_row(row)
        changed_row = {**row, "amount": "200000"}

        with self.assertRaisesMessage(ValueError, "different details"):
            import_equity_statement_row(changed_row)

        self.assertEqual(BankTransaction.objects.count(), 1)

    def test_statement_import_rolls_back_when_any_row_is_invalid(self):
        statement = SimpleUploadedFile(
            "statement.csv",
            (
                "reference,transaction_date,amount,narrative\n"
                "EQ-103,2026-12-18T09:30:00+03:00,100000,Unknown\n"
                "EQ-104,2026-12-18T09:31:00+03:00,-1,Invalid\n"
            ).encode(),
            content_type="text/csv",
        )

        with self.assertRaisesMessage(ValueError, "CSV row 3"):
            import_equity_statement(statement, self.manager)

        self.assertEqual(BankTransaction.objects.count(), 0)

    def test_staff_cannot_verify_payment(self):
        staff = User.objects.create_user("staff", password="password")
        StaffProfile.objects.create(user=staff, role="STAFF")
        PropertyAssignment.objects.create(property=self.property_one, staff=staff)
        _, payment = self.create_matched_payment(self.tenancy_one)
        self.client.force_login(staff)

        response = self.client.post(reverse("verify-payment", args=[payment.pk]))

        self.assertRedirects(response, reverse("payment-list"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, "PENDING")

    def test_manager_can_verify_and_open_receipt(self):
        self.create_charge(
            self.tenancy_one,
            Decimal("100.00"),
            date(2026, 1, 1),
        )
        _, payment = self.create_matched_payment(self.tenancy_one)
        self.client.force_login(self.manager)

        response = self.client.post(reverse("verify-payment", args=[payment.pk]))

        self.assertRedirects(response, reverse("payment-list"))
        payment.refresh_from_db()
        self.assertEqual(payment.status, "VERIFIED")
        receipt_response = self.client.get(
            reverse("payment-receipt", args=[payment.pk])
        )
        self.assertEqual(receipt_response.status_code, 200)
        self.assertContains(receipt_response, payment.bank_reference)

    def test_staff_cannot_view_receipt_for_unassigned_property(self):
        staff = User.objects.create_user("limited", password="password")
        StaffProfile.objects.create(user=staff, role="STAFF")
        PropertyAssignment.objects.create(property=self.property_one, staff=staff)
        _, payment = self.create_matched_payment(
            self.tenancy_two,
            amount="200.00",
            reference="BANK-OTHER",
        )
        verify_and_allocate(payment, self.manager)
        self.client.force_login(staff)

        response = self.client.get(reverse("payment-receipt", args=[payment.pk]))

        self.assertEqual(response.status_code, 404)

    def test_cash_is_recorded_with_unique_receipt_then_verified(self):
        charge = self.create_charge(
            self.tenancy_one,
            Decimal("100.00"),
            date(2026, 1, 1),
        )
        payment = record_cash_payment(
            tenancy=self.tenancy_one,
            amount="100.00",
            payment_date=timezone.now(),
            payer_name="Alice Tenant",
            source_note="Paid at the office",
            user=self.manager,
        )

        self.assertEqual(payment.status, "PENDING")
        self.assertEqual(payment.method, "CASH")
        self.assertEqual(payment.receipt_number, f"CASH-{payment.pk:08d}")
        self.assertIsNone(payment.bank_reference)

        verify_and_allocate(payment, self.manager)
        payment.refresh_from_db()
        charge.refresh_from_db()
        self.assertEqual(payment.status, "VERIFIED")
        self.assertEqual(charge.balance, Decimal("0.00"))
        self.client.force_login(self.manager)
        receipt = self.client.get(reverse("payment-receipt", args=[payment.pk]))
        self.assertEqual(receipt.status_code, 200)
        self.assertContains(receipt, payment.receipt_number)
        self.assertContains(receipt, "Verified cash payment")

    def test_cash_allocation_clears_rent_before_late_fee(self):
        charge = self.create_charge(
            self.tenancy_one,
            Decimal("100.00"),
            date(2026, 1, 1),
        )
        late_fee = LateFeeAssessment.objects.create(
            rent_charge=charge,
            assessment_date=date(2026, 1, 6),
            amount=Decimal("10.00"),
        )
        payment = record_cash_payment(
            tenancy=self.tenancy_one,
            amount="100.00",
            payment_date=timezone.now(),
            user=self.manager,
        )

        verify_and_allocate(payment, self.manager)

        self.assertEqual(charge.balance, Decimal("0.00"))
        self.assertEqual(late_fee.balance, Decimal("10.00"))
        allocation = PaymentAllocation.objects.get(payment=payment)
        self.assertEqual(allocation.rent_charge, charge)
        self.assertIsNone(allocation.late_fee)

    def test_earlier_bank_payment_reverses_only_later_penalties(self):
        charge = RentCharge.objects.create(
            tenancy=self.tenancy_one,
            billing_month=date(2026, 1, 1),
            amount=Decimal("100.00"),
            due_date=date(2026, 1, 5),
            grace_days_snapshot=0,
            penalties_enabled_snapshot=True,
            daily_late_fee_snapshot=Decimal("10.00"),
        )
        assess_late_fees(date(2026, 1, 10))
        transaction_date = timezone.make_aware(datetime(2026, 1, 7, 9, 0))
        bank_transaction = BankTransaction.objects.create(
            bank_reference="DELAYED-BANK-1",
            transaction_date=transaction_date,
            amount=Decimal("100.00"),
            narrative=f"Rent {self.tenancy_one.payment_reference}",
        )
        payment = match_transaction(bank_transaction, self.tenancy_one, self.manager)

        verify_and_allocate(payment, self.manager)

        active_dates = list(
            charge.late_fee_assessments.filter(status="ACTIVE").values_list(
                "assessment_date", flat=True
            )
        )
        reversed_dates = list(
            charge.late_fee_assessments.filter(status="REVERSED").values_list(
                "assessment_date", flat=True
            )
        )
        self.assertEqual(active_dates, [date(2026, 1, 6), date(2026, 1, 7)])
        self.assertEqual(
            reversed_dates,
            [date(2026, 1, 8), date(2026, 1, 9), date(2026, 1, 10)],
        )

    def test_staff_cannot_record_cash_for_an_unassigned_property(self):
        staff = User.objects.create_user("cashier", password="password")
        StaffProfile.objects.create(user=staff, role="STAFF")
        PropertyAssignment.objects.create(property=self.property_one, staff=staff)
        self.client.force_login(staff)

        response = self.client.post(
            reverse("record-cash-payment"),
            {
                "tenancy": self.tenancy_two.pk,
                "amount": "200.00",
                "payment_date": timezone.localtime().strftime("%Y-%m-%dT%H:%M"),
            },
        )

        self.assertRedirects(response, reverse("payment-list"))
        self.assertFalse(Payment.objects.filter(method="CASH").exists())

    def test_tenant_statement_is_property_scoped(self):
        staff = User.objects.create_user("statement-staff", password="password")
        StaffProfile.objects.create(user=staff, role="STAFF")
        PropertyAssignment.objects.create(property=self.property_one, staff=staff)
        self.client.force_login(staff)

        visible = self.client.get(
            reverse("tenancy-statement", args=[self.tenancy_one.pk])
        )
        hidden = self.client.get(
            reverse("tenancy-statement", args=[self.tenancy_two.pk])
        )

        self.assertEqual(visible.status_code, 200)
        self.assertContains(visible, self.tenancy_one.payment_reference)
        self.assertEqual(hidden.status_code, 404)


    def test_cash_handover_cannot_be_self_confirmed(self):
        from payments.models import CashHandover
        h = CashHandover.objects.create(collector=self.manager, expected=100, declared=100)
        self.client.force_login(self.manager)
        response = self.client.post(reverse("cash-handover-receive", args=[h.pk]), {"amount":"100"})
        self.assertEqual(response.status_code, 403)
        h.refresh_from_db()
        self.assertIsNone(h.received_at)

    def test_cash_deposit_cannot_be_self_reconciled(self):
        from payments.models import CashHandover, CashBankDeposit
        h = CashHandover.objects.create(collector=self.manager, expected=100, declared=100, counted=100, received_at=timezone.now())
        d = CashBankDeposit.objects.create(handover=h, reference="DEPOSIT-1", amount=100, submitted_by=self.manager)
        self.client.force_login(self.manager)
        response = self.client.post(reverse("cash-deposit-reconcile", args=[d.pk]))
        self.assertEqual(response.status_code, 403)
        d.refresh_from_db()
        self.assertIsNone(d.verified_at)
