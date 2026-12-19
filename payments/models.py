import uuid
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from core.models import TimeStampedModel
from rent.models import LateFeeAssessment, RentCharge
from tenants.models import Tenancy


class Payment(TimeStampedModel):
    STATUS = [
        ("PENDING", "Pending"),
        ("VERIFIED", "Verified"),
        ("REJECTED", "Rejected"),
        ("REVERSED", "Reversed"),
    ]
    METHOD = [
        ("MOBILE", "Mobile money"),
        ("CASH", "Cash"),
        ("BANK_TRANSFER", "Bank transfer"),
        ("MANUAL_BANK", "Manual bank reconciliation"),
    ]

    tenancy = models.ForeignKey(
        Tenancy,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    method = models.CharField(
        max_length=30,
        choices=METHOD,
        default="BANK_TRANSFER",
    )
    bank_reference = models.CharField(
        max_length=120,
        unique=True,
        null=True,
        blank=True,
    )
    receipt_number = models.CharField(
        max_length=40,
        unique=True,
        null=True,
        blank=True,
    )
    payer_name = models.CharField(max_length=160, blank=True)
    payment_date = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS, default="PENDING")
    recorded_by = models.ForeignKey(
        "auth.User",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="recorded_payments",
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        "auth.User",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="verified_payments",
    )
    source_note = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.display_reference} - {self.amount}"

    @property
    def display_reference(self):
        return self.receipt_number or self.bank_reference or f"Payment {self.pk}"

    @property
    def allocated_amount(self):
        return self.allocations.aggregate(total=models.Sum("allocated_amount"))[
            "total"
        ] or Decimal("0.00")

    @property
    def refunded_amount(self):
        return sum((item.amount for item in self.refunds.all()), Decimal("0.00"))

    @property
    def unallocated_amount(self):
        return self.amount - self.allocated_amount - self.refunded_amount


class CurrentAllocations(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(retired_at__isnull=True)


class PaymentAllocation(TimeStampedModel):
    objects = CurrentAllocations()
    history = models.Manager()
    retired_at = models.DateTimeField(null=True, editable=False)

    payment = models.ForeignKey(
        Payment,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    rent_charge = models.ForeignKey(
        RentCharge,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    late_fee = models.ForeignKey(
        LateFeeAssessment,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    allocated_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(rent_charge__isnull=False, late_fee__isnull=True)
                    | Q(rent_charge__isnull=True, late_fee__isnull=False)
                ),
                name="allocation_has_exactly_one_target",
            ),
            models.UniqueConstraint(
                fields=["payment", "rent_charge"],
                condition=Q(rent_charge__isnull=False, retired_at__isnull=True),
                name="unique_payment_rent_allocation",
            ),
            models.UniqueConstraint(
                fields=["payment", "late_fee"],
                condition=Q(late_fee__isnull=False, retired_at__isnull=True),
                name="unique_payment_late_fee_allocation",
            ),
        ]

    @property
    def target_label(self):
        if self.rent_charge_id:
            return f"Rent {self.rent_charge.period_start:%d %b %Y}"
        return f"Late fee {self.late_fee.assessment_date:%d %b %Y}"


class BankTransaction(TimeStampedModel):
    RECONCILIATION_STATUS = [
        ("UNMATCHED", "Unmatched"),
        ("MATCHED", "Matched, awaiting verification"),
        ("RECONCILED", "Reconciled"),
    ]

    bank_name = models.CharField(max_length=80, default="Equity Bank Uganda")
    bank_reference = models.CharField(max_length=120, unique=True)
    transaction_date = models.DateTimeField()
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    narrative = models.CharField(max_length=255, blank=True)
    matched_payment = models.OneToOneField(
        Payment,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="bank_transaction",
    )
    reconciliation_status = models.CharField(
        max_length=20,
        choices=RECONCILIATION_STATUS,
        default="UNMATCHED",
    )


class CollectionAttempt(TimeStampedModel):
    reference = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    tenancy = models.ForeignKey(
        Tenancy, on_delete=models.PROTECT, related_name="attempts"
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    phone = models.CharField(max_length=13)
    network = models.CharField(
        max_length=10, choices=[("MTN", "MTN MoMo"), ("AIRTEL", "Airtel Money")]
    )
    status = models.CharField(max_length=12, default="PENDING")
    payment = models.OneToOneField(Payment, null=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["tenancy"],
                condition=Q(status="PENDING"),
                name="single_pending_mobile_request",
            )
        ]


class CashSubmission(models.Model):
    key = models.UUIDField(primary_key=True)
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT)


class CashHandover(TimeStampedModel):
    collector = models.ForeignKey("auth.User", on_delete=models.PROTECT, related_name="cash_handovers")
    expected = models.DecimalField(max_digits=14, decimal_places=2)
    declared = models.DecimalField(max_digits=14, decimal_places=2)
    counted = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    received_by = models.ForeignKey("auth.User", on_delete=models.PROTECT, null=True, blank=True, related_name="received_cash_handovers")
    received_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=255, blank=True)
    reconciliation_note = models.CharField(max_length=255, blank=True)
    payments = models.ManyToManyField(Payment, through="CashHandoverItem", related_name="cash_handovers")

    @property
    def discrepancy(self):
        return None if self.counted is None else self.counted - self.expected


class CashHandoverItem(models.Model):
    handover = models.ForeignKey(CashHandover, on_delete=models.PROTECT, related_name="items")
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT, related_name="handover_item")
    amount = models.DecimalField(max_digits=14, decimal_places=2)


class CashDiscrepancyResolution(TimeStampedModel):
    handover = models.OneToOneField(CashHandover, on_delete=models.PROTECT, related_name="resolution")
    outcome = models.CharField(max_length=20, choices=[("RECOVERED","Recovered"),("WRITE_OFF","Authorized write-off"),("EXCESS","Excess accounted for")])
    note = models.CharField(max_length=255)
    resolved_by = models.ForeignKey("auth.User", on_delete=models.PROTECT)


class CashBankDeposit(TimeStampedModel):
    handover = models.OneToOneField(CashHandover, on_delete=models.PROTECT, related_name="deposit")
    reference = models.CharField(max_length=120, unique=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    submitted_by = models.ForeignKey("auth.User", on_delete=models.PROTECT, related_name="submitted_cash_deposits")
    bank_transaction = models.OneToOneField(BankTransaction, on_delete=models.PROTECT, null=True, blank=True)
    verified_by = models.ForeignKey("auth.User", on_delete=models.PROTECT, null=True, blank=True, related_name="verified_cash_deposits")
    verified_at = models.DateTimeField(null=True, blank=True)


class ReceiptSMS(TimeStampedModel):
    payment = models.OneToOneField(Payment, on_delete=models.PROTECT, related_name="receipt_sms")
    phone = models.CharField(max_length=13)
    status = models.CharField(max_length=24, default="QUEUED")
    sid = models.CharField(max_length=64, blank=True)
