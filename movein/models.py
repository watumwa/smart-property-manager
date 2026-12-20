from django.db import models
from django.db.models import Q

from core.models import TimeStampedModel


class MoveIn(TimeStampedModel):
    tenancy = models.OneToOneField("tenants.Tenancy", on_delete=models.PROTECT, related_name="move_in")
    cancelled = models.BooleanField(default=False)
    months = models.PositiveIntegerField(default=1)
    rent_target = models.DecimalField(max_digits=18, decimal_places=2)
    fee_label = models.CharField(max_length=100, blank=True)
    fee = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(months__gte=1, rent_target__gte=0, fee__gte=0), name="movein_nonnegative_terms")
        ]


class Settlement(TimeStampedModel):
    """Evidence of a completed external transaction, separate from rent receipts."""
    tenancy = models.ForeignKey("tenants.Tenancy", on_delete=models.PROTECT, related_name="settlements")
    payment = models.ForeignKey("payments.Payment", on_delete=models.PROTECT, null=True, related_name="refunds")
    kind = models.CharField(max_length=12, choices=[("RENT_REFUND", "Rent credit refund"), ("FEE", "Move-in fee received")])
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=80, unique=True)
    reason = models.CharField(max_length=255)
    actor = models.ForeignKey("auth.User", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name="positive_movein_settlement"),
            models.CheckConstraint(
                condition=Q(kind="RENT_REFUND", payment__isnull=False) | Q(kind="FEE", payment__isnull=True),
                name="movein_refund_source",
            ),
        ]


class VacateNotice(TimeStampedModel):
    tenancy = models.ForeignKey("tenants.Tenancy", on_delete=models.PROTECT, related_name="vacate_notices")
    recorded_by = models.ForeignKey("auth.User", on_delete=models.PROTECT)
    intended_date = models.DateField()
    note = models.CharField(max_length=255, blank=True)
    withdrawn = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenancy"], condition=Q(withdrawn=False), name="one_live_notice")
        ]


class Inspection(TimeStampedModel):
    tenancy = models.ForeignKey("tenants.Tenancy", on_delete=models.PROTECT, related_name="inspections")
    stage = models.CharField(max_length=3, choices=[("IN", "Move-in"), ("OUT", "Move-out")])
    inspector = models.ForeignKey("auth.User", on_delete=models.PROTECT)
    inspected_on = models.DateField()
    checklist = models.JSONField()
    notes = models.CharField(max_length=600, blank=True)
    superseded = models.BooleanField(default=False)
    deposit_balance = models.DecimalField(max_digits=14, decimal_places=2)
    tenant_name = models.CharField(max_length=150, blank=True)
    signed_by = models.ForeignKey("auth.User", on_delete=models.PROTECT, related_name="+", null=True)
    signed_at = models.DateTimeField(null=True)
    representative = models.CharField(max_length=150, blank=True)
    approved_by = models.ForeignKey("auth.User", on_delete=models.PROTECT, related_name="+", null=True)
    approved_at = models.DateTimeField(null=True)
    refund_reference = models.CharField(max_length=80, blank=True)
    settled_at = models.DateTimeField(null=True)
    closed_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["tenancy", "stage"], condition=Q(superseded=False), name="one_current_inspection")
        ]

    @property
    def cost(self):
        from decimal import Decimal
        return sum((Decimal(row["cost"]) for row in self.checklist), Decimal(0))

    @property
    def deduction(self):
        return min(self.cost, self.deposit_balance)

    @property
    def refund(self):
        return self.deposit_balance - self.deduction

    @property
    def excess(self):
        return self.cost - self.deduction


class InspectionPhoto(models.Model):
    inspection = models.ForeignKey(Inspection, on_delete=models.PROTECT, related_name="photos")
    area = models.CharField(max_length=40)
    jpeg = models.BinaryField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["inspection", "area"], name="one_inspection_photo_per_area")
        ]
