import csv
import io
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from movein.services import SCHEDULED, eligible
from django.db.models import Q
from operations.models import AuditLog
from rent.models import LateFeeAssessment, RentCharge
from rent.services import reconcile_late_fees_for_charge
from tenants.models import DepositEntry, Tenancy

from .models import BankTransaction, Payment, PaymentAllocation

REQUIRED_STATEMENT_COLUMNS = {
    "reference",
    "transaction_date",
    "amount",
    "narrative",
}


def _parse_transaction_date(value):
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("transaction_date must use ISO format") from exc
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _parse_amount(value):
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, AttributeError) as exc:
        raise ValueError("amount must be a valid number") from exc
    if (
        not amount.is_finite()
        or abs(amount) >= Decimal("1000000000000")
        or amount != amount.quantize(Decimal("0.01"))
    ):
        raise ValueError("Enter a valid amount with up to two decimal places")
    if amount <= 0:
        raise ValueError("amount must be greater than zero")
    return amount


@transaction.atomic
def import_equity_statement_row(row):
    """Import one normalized incoming transaction without changing duplicates."""
    reference = str(row.get("reference", "")).strip()
    if not reference:
        raise ValueError("reference is required")

    transaction_date = _parse_transaction_date(row.get("transaction_date", ""))
    amount = _parse_amount(row.get("amount", ""))
    narrative = str(row.get("narrative", "")).strip()

    existing = (
        BankTransaction.objects.select_for_update()
        .filter(bank_reference=reference)
        .first()
    )
    if existing:
        same_transaction = (
            existing.transaction_date == transaction_date
            and existing.amount == amount
            and existing.narrative == narrative
        )
        if not same_transaction:
            raise ValueError(
                f"Bank reference {reference} already exists with different details"
            )
        return existing, False

    bank_transaction = BankTransaction(
        bank_reference=reference,
        transaction_date=transaction_date,
        amount=amount,
        narrative=narrative,
    )
    try:
        bank_transaction.full_clean()
    except ValidationError as exc:
        raise ValueError("; ".join(exc.messages)) from exc
    bank_transaction.save()
    return bank_transaction, True


def _reference_is_in_narrative(reference, narrative):
    pattern = rf"(?<![A-Z0-9]){re.escape(reference.upper())}(?![A-Z0-9])"
    return bool(re.search(pattern, narrative.upper()))


def find_tenancy_from_narrative(narrative):
    matches = [
        tenancy
        for tenancy in Tenancy.objects.filter(
            Q(status="ACTIVE") | SCHEDULED,
            payment_reference__isnull=False,
        ).select_related("tenant", "unit__property")
        if _reference_is_in_narrative(tenancy.payment_reference, narrative)
    ]
    return matches[0] if len(matches) == 1 else None


def _security_deposit_reference(reference):
    return bool(reference and DepositEntry.objects.filter(
        reference__iexact=reference, kind="RECEIPT"
    ).exists())


def _security_deposit_narrative(narrative):
    return bool(re.search(
        r"\b(?:security|refundable|rental|rent|damage|tenancy)\s+deposit\b|\bdeposit\s+for\s+(?:security|damages)\b",
        narrative or "", re.IGNORECASE,
    ))


@transaction.atomic
def match_transaction(bank_transaction, tenancy, user=None, automatic=False):
    bank_transaction = BankTransaction.objects.select_for_update().get(
        pk=bank_transaction.pk
    )
    tenancy = Tenancy.objects.select_for_update(of=("self",)).select_related("tenant", "unit__property").get(
        pk=tenancy.pk
    )

    from .models import CashBankDeposit
    if CashBankDeposit.objects.filter(reference=bank_transaction.bank_reference).exists():
        raise ValueError("This bank reference is reserved for a cash deposit")
    if _security_deposit_reference(bank_transaction.bank_reference) or _security_deposit_narrative(bank_transaction.narrative):
        raise ValueError("Security deposit transactions must be recorded in the separate deposit ledger.")
    if bank_transaction.matched_payment_id:
        if bank_transaction.matched_payment.tenancy_id == tenancy.pk:
            return bank_transaction.matched_payment
        raise ValueError("This bank transaction is already matched")
    if bank_transaction.reconciliation_status != "UNMATCHED":
        raise ValueError("Only unmatched bank transactions can be matched")
    if not eligible(tenancy):
        raise ValueError("Select a confirmed tenancy")

    payment = (
        Payment.objects.select_for_update()
        .filter(bank_reference=bank_transaction.bank_reference)
        .first()
    )
    if payment:
        if (
            payment.tenancy_id != tenancy.pk
            or payment.amount != bank_transaction.amount
            or payment.status != "PENDING"
        ):
            raise ValueError("An incompatible payment already uses this bank reference")
        if (
            BankTransaction.objects.filter(matched_payment=payment)
            .exclude(pk=bank_transaction.pk)
            .exists()
        ):
            raise ValueError("This payment is already backed by another transaction")
    else:
        payment = Payment.objects.create(
            tenancy=tenancy,
            amount=bank_transaction.amount,
            method="BANK_TRANSFER",
            bank_reference=bank_transaction.bank_reference,
            payment_date=bank_transaction.transaction_date,
            source_note=(
                "Matched automatically from exact tenancy payment reference"
                if automatic
                else "Matched by a manager from an imported bank transaction"
            ),
        )
    bank_transaction.matched_payment = payment
    bank_transaction.reconciliation_status = "MATCHED"
    bank_transaction.save(
        update_fields=["matched_payment", "reconciliation_status", "updated_at"]
    )
    AuditLog.objects.create(
        user=user,
        action="AUTO_MATCH_BANK_TRANSACTION" if automatic else "MATCH_BANK_TRANSACTION",
        model_name="BankTransaction",
        record_id=str(bank_transaction.pk),
        details={
            "bank_reference": bank_transaction.bank_reference,
            "payment_id": payment.pk,
            "tenancy_id": tenancy.pk,
        },
    )
    return payment


def auto_match_transaction(bank_transaction):
    if _security_deposit_reference(bank_transaction.bank_reference) or _security_deposit_narrative(bank_transaction.narrative):
        return None
    from .models import CashBankDeposit
    if CashBankDeposit.objects.filter(reference=bank_transaction.bank_reference).exists():
        return None
    tenancy = find_tenancy_from_narrative(bank_transaction.narrative)
    if not tenancy:
        return None
    return match_transaction(
        bank_transaction,
        tenancy,
        user=None,
        automatic=True,
    )


@transaction.atomic
def import_equity_statement(uploaded_file, user=None):
    try:
        content = uploaded_file.read().decode("utf-8-sig")
    except (AttributeError, UnicodeDecodeError) as exc:
        raise ValueError("The statement must be a UTF-8 CSV file") from exc

    reader = csv.DictReader(io.StringIO(content))
    headers = {header.strip() for header in (reader.fieldnames or []) if header}
    missing = REQUIRED_STATEMENT_COLUMNS - headers
    if missing:
        raise ValueError("Missing CSV column(s): " + ", ".join(sorted(missing)))
    reader.fieldnames = [header.strip() for header in reader.fieldnames]

    created_count = 0
    duplicate_count = 0
    matched_count = 0
    row_count = 0
    for row_number, row in enumerate(reader, start=2):
        if not any(str(value or "").strip() for value in row.values()):
            continue
        row_count += 1
        try:
            bank_transaction, was_created = import_equity_statement_row(row)
            if was_created:
                created_count += 1
                if auto_match_transaction(bank_transaction):
                    matched_count += 1
            else:
                duplicate_count += 1
        except ValueError as exc:
            raise ValueError(f"CSV row {row_number}: {exc}") from exc

    if not row_count:
        raise ValueError("The statement does not contain any transaction rows")

    AuditLog.objects.create(
        user=user,
        action="IMPORT_BANK_STATEMENT",
        model_name="BankTransaction",
        details={
            "rows": row_count,
            "created": created_count,
            "duplicates": duplicate_count,
            "auto_matched": matched_count,
        },
    )
    return {
        "rows": row_count,
        "created": created_count,
        "duplicates": duplicate_count,
        "auto_matched": matched_count,
    }


@transaction.atomic
def record_cash_payment(
    tenancy,
    amount,
    payment_date,
    user,
    payer_name="",
    source_note="",
):
    tenancy = Tenancy.objects.select_for_update(of=("self",)).select_related("tenant", "unit__property").get(
        pk=tenancy.pk
    )
    if not eligible(tenancy):
        raise ValueError("Cash requires a confirmed tenancy")
    amount = _parse_amount(amount)
    if not payment_date:
        raise ValueError("Payment date is required")
    if payment_date > timezone.now():
        raise ValueError("Payment date cannot be in the future")

    payment = Payment.objects.create(
        tenancy=tenancy,
        amount=amount,
        method="CASH",
        payment_date=payment_date,
        payer_name=payer_name.strip() or tenancy.tenant.full_name,
        recorded_by=user,
        source_note=source_note.strip(),
    )
    payment.receipt_number = f"CASH-{payment.pk:08d}"
    payment.save(update_fields=["receipt_number", "updated_at"])
    AuditLog.objects.create(
        user=user,
        action="RECORD_CASH_PAYMENT",
        model_name="Payment",
        record_id=str(payment.pk),
        details={
            "receipt_number": payment.receipt_number,
            "tenancy_id": tenancy.pk,
            "amount": str(amount),
            "payment_date": payment_date.isoformat(),
        },
    )
    return payment


def _allocate_payment(payment, targets, target_field):
    remaining = payment.unallocated_amount
    for target in targets:
        outstanding = target.balance
        if outstanding <= 0:
            continue
        portion = min(remaining, outstanding)
        if portion:
            PaymentAllocation.objects.create(
                payment=payment,
                allocated_amount=portion,
                **{target_field: target},
            )
            remaining -= portion
            if target_field == "rent_charge":
                target.refresh_status()
            else:
                target.rent_charge.refresh_status()
        if remaining <= 0:
            break
    return remaining


def _allocate_to_outstanding_account(payment):
    charges = list(
        RentCharge.objects.select_for_update()
        .filter(tenancy=payment.tenancy)
        .order_by("due_date", "id")
    )
    _allocate_payment(payment, charges, "rent_charge")

    # A bank payment may have been received before it was verified. Reconcile
    # any later penalties using the provider/cash-receipt payment date.
    for charge in charges:
        reconcile_late_fees_for_charge(charge)

    late_fees = list(
        LateFeeAssessment.objects.select_for_update()
        .select_related("rent_charge")
        .filter(rent_charge__tenancy=payment.tenancy, status="ACTIVE")
        .order_by("assessment_date", "id")
    )
    _allocate_payment(payment, late_fees, "late_fee")


@transaction.atomic
def verify_and_allocate(payment, user):
    Tenancy.objects.select_for_update().get(pk=payment.tenancy_id)
    payment = (
        Payment.objects.select_for_update()
        .select_related("tenancy__unit__property")
        .get(pk=payment.pk)
    )
    if payment.status == "VERIFIED":
        return payment
    if payment.status != "PENDING":
        raise ValueError("Only pending payments can be verified")

    bank_transaction = None
    if payment.method == "CASH":
        if not payment.receipt_number or not payment.recorded_by_id:
            raise ValueError("Cash payment is missing its receipt or cashier record")
        if not payment.payment_date:
            raise ValueError("Cash payment is missing its received date")
    else:
        try:
            bank_transaction = BankTransaction.objects.select_for_update().get(
                matched_payment=payment
            )
        except BankTransaction.DoesNotExist as exc:
            raise ValueError(
                "Payment cannot be verified without a matched bank transaction"
            ) from exc
        if bank_transaction.reconciliation_status != "MATCHED":
            raise ValueError("The bank transaction is not awaiting verification")
        if (
            bank_transaction.bank_reference != payment.bank_reference
            or bank_transaction.amount != payment.amount
        ):
            raise ValueError("Payment details do not agree with the bank transaction")

    return post_verified(payment, user, bank_transaction)


def _ensure_earlier_rent_charges(tenancy):
    """Materialize missing elapsed periods before allocating verified money.

    The caller holds the tenancy lock. Respect the recovery boundary so
    historical balances outside the managed account are not recreated.
    """
    from rent.periods import missing

    if tenancy.status != "ACTIVE" or not tenancy.start_date or not tenancy.recovery_from:
        return False
    # Only fill gaps preceding an existing bill. The billing scheduler owns
    # creation of later periods, and unused advance credit stays available.
    latest = tenancy.rent_charges.order_by("-billing_month").first()
    if latest is None:
        return False
    cutoff = min(timezone.localdate(), latest.billing_month)
    created = False
    for month, values in list(missing(tenancy, cutoff)):
        if month >= latest.billing_month:
            continue
        _, was_created = RentCharge.objects.get_or_create(
            tenancy=tenancy, billing_month=month, defaults=values
        )
        created = created or was_created
    return created


def post_verified(payment, user, bank_transaction=None):
    """Caller holds the tenancy lock and verified the source in this transaction."""
    from tenants.notices import notify

    if any(_security_deposit_reference(ref) for ref in (payment.bank_reference, payment.receipt_number)):
        raise ValueError("A security deposit receipt cannot be verified as rent.")
    if bank_transaction and _security_deposit_narrative(bank_transaction.narrative):
        raise ValueError("Security deposit transactions must be recorded in the separate deposit ledger.")

    notify(
        payment.tenancy_id,
        f"verified-{payment.pk}",
        f"Payment received · UGX {payment.amount:,.2f}. Your receipt is ready.",
    )
    payment.status = "VERIFIED"
    payment.verified_at = timezone.now()
    payment.verified_by = user
    payment.save(update_fields=["status", "verified_at", "verified_by", "updated_at"])
    if _ensure_earlier_rent_charges(payment.tenancy) or Payment.objects.filter(
        tenancy=payment.tenancy,
        status="VERIFIED",
        payment_date__gt=payment.payment_date,
    ).exists():
        rebuild_allocations(payment.tenancy, user)
    else:
        _allocate_to_outstanding_account(payment)
    if bank_transaction:
        bank_transaction.reconciliation_status = "RECONCILED"
        bank_transaction.save(update_fields=["reconciliation_status", "updated_at"])
    AuditLog.objects.create(
        user=user,
        action="VERIFY_PAYMENT",
        model_name="Payment",
        record_id=str(payment.pk),
        details={
            "reference": payment.display_reference,
            "method": payment.method,
            "tenancy_id": payment.tenancy_id,
            "amount": str(payment.amount),
            "unallocated_amount": str(payment.unallocated_amount),
        },
    )
    return payment


@transaction.atomic
def allocate_available_credit(tenancy):
    tenancy = Tenancy.objects.select_for_update().get(pk=tenancy.pk)
    if _ensure_earlier_rent_charges(tenancy):
        rebuild_allocations(tenancy, None)
        return
    payments = (
        Payment.objects.select_for_update()
        .filter(
            tenancy=tenancy,
            status="VERIFIED",
        )
        .order_by("payment_date", "id")
    )
    for payment in payments:
        if payment.unallocated_amount > 0:
            _allocate_to_outstanding_account(payment)


@transaction.atomic
def rebuild_allocations(tenancy, user, restore=False):
    """Replay in receipt order while retaining all previous allocation rows."""
    from rent.services import principal_outstanding_on_late_day

    tenancy = Tenancy.objects.select_for_update().get(pk=tenancy.pk)
    _ensure_earlier_rent_charges(tenancy)
    charges = list(tenancy.rent_charges.select_for_update().order_by("due_date", "pk"))
    changed = PaymentAllocation.objects.filter(payment__tenancy=tenancy).update(
        retired_at=timezone.now()
    )
    payments = list(
        tenancy.payments.select_for_update()
        .filter(status="VERIFIED")
        .order_by("payment_date", "pk")
    )
    for payment in payments:
        _allocate_payment(payment, charges, "rent_charge")
    for charge in charges:
        reconcile_late_fees_for_charge(charge)
        if restore:
            for fee in charge.late_fee_assessments.filter(
                status="REVERSED",
                change_reason="Automatically reversed after an earlier payment was verified.",
            ):
                if principal_outstanding_on_late_day(charge, fee.assessment_date) > 0:
                    fee.status = "ACTIVE"
                    fee.changed_at = timezone.now()
                    fee.changed_by = user
                    fee.change_reason = "Reinstated after payment reversal"
                    fee.save()
                    AuditLog.objects.create(
                        user=user,
                        action="RESTORE_FEE",
                        model_name="LateFeeAssessment",
                        record_id=str(fee.pk),
                    )
        charge.refresh_status()
    for payment in payments:
        _allocate_payment(
            payment,
            LateFeeAssessment.objects.filter(
                rent_charge__tenancy=tenancy, status="ACTIVE"
            ).order_by("assessment_date", "pk"),
            "late_fee",
        )
    AuditLog.objects.create(
        user=user,
        action="REALLOCATE",
        model_name="Tenancy",
        record_id=str(tenancy.pk),
        details={"retired": changed},
    )
