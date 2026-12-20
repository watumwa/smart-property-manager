import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from core.models import TimeStampedModel
from tenants.models import Tenancy


class RentCharge(TimeStampedModel):
    STATUS = [
        ("UNPAID", "Unpaid"),
        ("PARTIAL", "Partially paid"),
        ("PAID", "Paid"),
        ("OVERDUE", "Overdue"),
        ("PENALTY_DUE", "Rent paid, penalty due"),
        ("CREDIT", "Overpaid"),
    ]

    tenancy = models.ForeignKey(
        Tenancy,
        on_delete=models.PROTECT,
        related_name="rent_charges",
    )
    billing_month = models.DateField(help_text="Use the first day of the billing month")
    period_start = models.DateField()
    period_end = models.DateField()
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    due_date = models.DateField()
    grace_days_snapshot = models.PositiveSmallIntegerField(default=0)
    penalties_enabled_snapshot = models.BooleanField(default=False)
    daily_late_fee_snapshot = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )
    late_fee_cap_snapshot = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    status = models.CharField(max_length=20, choices=STATUS, default="UNPAID")

    class Meta:
        unique_together = ("tenancy", "billing_month")
        ordering = ("due_date",)

    @property
    def amount_paid(self):
        return self.allocations.aggregate(value=models.Sum("allocated_amount"))[
            "value"
        ] or Decimal("0.00")

    @property
    def balance(self):
        return max(Decimal("0.00"), self.amount - self.amount_paid)

    @property
    def grace_deadline(self):
        return self.due_date + timedelta(days=self.grace_days_snapshot)

    @property
    def late_fee_total(self):
        return self.late_fee_assessments.filter(status="ACTIVE").aggregate(
            value=models.Sum("amount")
        )["value"] or Decimal("0.00")

    @property
    def late_fee_paid(self):
        return self.late_fee_assessments.filter(status="ACTIVE").aggregate(
            value=models.Sum(
                "allocations__allocated_amount",
                filter=models.Q(allocations__retired_at__isnull=True),
            )
        )["value"] or Decimal("0.00")

    @property
    def late_fee_balance(self):
        return max(Decimal("0.00"), self.late_fee_total - self.late_fee_paid)

    @property
    def total_balance(self):
        return self.balance + self.late_fee_balance

    def save(self, *args, **kwargs):
        if not self.period_start:
            self.period_start = self.due_date
        if not self.period_end:
            year = self.period_start.year + (self.period_start.month == 12)
            month = (self.period_start.month % 12) + 1
            next_due = date(
                year,
                month,
                min(
                    self.period_start.day,
                    calendar.monthrange(year, month)[1],
                ),
            )
            self.period_end = next_due - timedelta(days=1)
        super().save(*args, **kwargs)

    def refresh_status(self):
        if self.balance <= 0 and self.late_fee_balance <= 0:
            self.status = "PAID"
        elif self.balance <= 0:
            self.status = "PENALTY_DUE"
        elif self.amount_paid > 0:
            self.status = "PARTIAL"
        elif self.due_date < timezone.localdate():
            self.status = "OVERDUE"
        else:
            self.status = "UNPAID"
        self.save(update_fields=["status", "updated_at"])


class LateFeeAssessment(TimeStampedModel):
    STATUS = [
        ("ACTIVE", "Active"),
        ("WAIVED", "Waived"),
        ("REVERSED", "Reversed"),
    ]

    rent_charge = models.ForeignKey(
        RentCharge,
        on_delete=models.PROTECT,
        related_name="late_fee_assessments",
    )
    assessment_date = models.DateField()
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0.01)],
    )
    status = models.CharField(max_length=20, choices=STATUS, default="ACTIVE")
    assessed_automatically = models.BooleanField(default=True)
    changed_by = models.ForeignKey(
        "auth.User",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="changed_late_fees",
    )
    changed_at = models.DateTimeField(null=True, blank=True)
    change_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ("assessment_date", "id")
        constraints = [
            models.UniqueConstraint(
                fields=["rent_charge", "assessment_date"],
                name="unique_daily_late_fee_per_rent_charge",
            )
        ]

    @property
    def amount_paid(self):
        return self.allocations.aggregate(value=models.Sum("allocated_amount"))[
            "value"
        ] or Decimal("0.00")

    @property
    def balance(self):
        if self.status != "ACTIVE":
            return Decimal("0.00")
        return max(Decimal("0.00"), self.amount - self.amount_paid)

    def __str__(self):
        return f"Late fee {self.assessment_date} - {self.rent_charge}"


class ManagementFee(TimeStampedModel):
    STATUS = [("DUE", "Due"), ("PAID", "Paid"), ("WAIVED", "Waived")]
    property = models.ForeignKey(
        "properties.Property",
        on_delete=models.PROTECT,
        related_name="management_fees",
    )
    billing_month = models.DateField()
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    due_date = models.DateField()
    status = models.CharField(max_length=20, choices=STATUS, default="DUE")
    notes = models.TextField(blank=True)

    class Meta:
        unique_together = ("property", "billing_month")


class CollectionCase(TimeStampedModel):
    """One follow-up per bill. The allocation ledger remains authoritative."""
    charge = models.OneToOneField(RentCharge, on_delete=models.PROTECT, related_name="followup")
    collector = models.ForeignKey("auth.User", null=True, on_delete=models.PROTECT)
    deadline = models.DateField()
    outcome = models.CharField(max_length=16, blank=True)
    revisit = models.DateField(null=True)
    escalated = models.BooleanField(default=False)
    disputed = models.BooleanField(default=False)
    closed = models.BooleanField(default=False, db_index=True)


class CollectionEvent(TimeStampedModel):
    case = models.ForeignKey(CollectionCase, related_name="events", on_delete=models.PROTECT)
    actor = models.ForeignKey("auth.User", null=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=60)
    note = models.TextField(blank=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    paid_on = models.DateField(null=True)

    class Meta:
        ordering = ["-pk"]
