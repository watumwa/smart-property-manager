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
