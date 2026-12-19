from django.core.validators import MinValueValidator
from django.db import models

from core.models import TimeStampedModel
from properties.models import Property, Unit


class UtilityBill(TimeStampedModel):
    tenancy = models.ForeignKey(
        "tenants.Tenancy",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="utilities",
    )
    TYPES = [("WATER", "Water"), ("ELECTRICITY", "Electricity"), ("OTHER", "Other")]
    PAYER = [("LANDLORD", "Landlord"), ("TENANT", "Tenant"), ("MANAGER", "Manager")]
    property = models.ForeignKey(
        Property, on_delete=models.PROTECT, related_name="utility_bills"
    )
    unit = models.ForeignKey(Unit, null=True, blank=True, on_delete=models.PROTECT)
    utility_type = models.CharField(max_length=20, choices=TYPES)
    payer = models.CharField(max_length=20, choices=PAYER, default="LANDLORD")
    account_or_meter_number = models.CharField(max_length=100, blank=True)
    billing_period = models.DateField()
    amount = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(0)]
    )
    due_date = models.DateField()
    paid_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, default="PENDING")
    reference = models.CharField(max_length=100, blank=True)


class MaintenanceRequest(TimeStampedModel):
    tenancy = models.ForeignKey(
        "tenants.Tenancy",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="repairs",
    )
    PRIORITY = [
        ("LOW", "Low"),
        ("NORMAL", "Normal"),
        ("HIGH", "High"),
        ("URGENT", "Urgent"),
    ]
    STATUS = [
        ("OPEN", "Open"),
        ("REVIEW", "Under review"),
        ("APPROVED", "Approved"),
        ("IN_PROGRESS", "In progress"),
        ("COMPLETED", "Completed"),
        ("CANCELLED", "Cancelled"),
    ]
    property = models.ForeignKey(
        Property, on_delete=models.PROTECT, related_name="maintenance_requests"
    )
    unit = models.ForeignKey(Unit, null=True, blank=True, on_delete=models.PROTECT)
    reported_by = models.CharField(max_length=150, blank=True)
    description = models.TextField()
    priority = models.CharField(max_length=20, choices=PRIORITY, default="NORMAL")
    status = models.CharField(max_length=20, choices=STATUS, default="OPEN")
    estimated_cost = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    actual_cost = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )
    assigned_to = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.PROTECT
    )
    completed_at = models.DateTimeField(null=True, blank=True)


class Expense(TimeStampedModel):
    utility = models.OneToOneField(
        UtilityBill, null=True, blank=True, on_delete=models.PROTECT
    )
    repair = models.OneToOneField(
        MaintenanceRequest, null=True, blank=True, on_delete=models.PROTECT
    )
    submitted_by = models.ForeignKey("auth.User", null=True, on_delete=models.PROTECT)
    paid_at = models.DateTimeField(null=True)
    reference = models.CharField(max_length=100, blank=True)
    STATUS = [
        ("PENDING", "Pending approval"),
        ("APPROVED", "Approved"),
        ("PAID", "Paid"),
        ("REJECTED", "Rejected"),
    ]
    property = models.ForeignKey(
        Property, on_delete=models.PROTECT, related_name="expenses"
    )
    category = models.CharField(max_length=100)
    description = models.CharField(max_length=255)
    amount = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(0)]
    )
    incurred_on = models.DateField()
    status = models.CharField(max_length=20, choices=STATUS, default="PENDING")
    approved_by = models.ForeignKey(
        "auth.User",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="approved_expenses",
    )


class AuditLog(TimeStampedModel):
    user = models.ForeignKey(
        "auth.User", null=True, blank=True, on_delete=models.SET_NULL
    )
    action = models.CharField(max_length=100)
    model_name = models.CharField(max_length=100)
    record_id = models.CharField(max_length=80, blank=True)
    details = models.JSONField(default=dict, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)


class CommissionTerm(TimeStampedModel):
    property = models.ForeignKey(
        Property, on_delete=models.PROTECT, related_name="commission_terms"
    )
    landlord = models.ForeignKey("properties.Landlord", on_delete=models.PROTECT)
    effective_month = models.DateField()
    percent = models.DecimalField(max_digits=5, decimal_places=2)
    opening_balance = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    created_by = models.ForeignKey("auth.User", on_delete=models.PROTECT)
    agreement = models.CharField(max_length=180)
    direct_methods = models.JSONField(default=list)

    def channels(self):
        from payments.models import Payment

        return (
            ", ".join(
                label for key, label in Payment.METHOD if key in self.direct_methods
            )
            or "None"
        )

    class Meta:
        ordering = ["effective_month"]
        constraints = [
            models.UniqueConstraint(
                fields=["property", "effective_month"],
                name="unique_property_commission_month",
            ),
            models.CheckConstraint(
                condition=models.Q(percent__gte=0, percent__lte=100),
                name="commission_percentage_range",
            ),
        ]


class LandlordPayout(TimeStampedModel):
    STATUS = [
        ("PENDING", "Pending approval"),
        ("APPROVED", "Approved"),
        ("PAID", "Paid"),
        ("REJECTED", "Rejected"),
        ("CANCELLED", "Cancelled"),
    ]
    property = models.ForeignKey(
        Property, on_delete=models.PROTECT, related_name="payouts"
    )
    landlord = models.ForeignKey("properties.Landlord", on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=16, decimal_places=0)
    submission = models.UUIDField(unique=True)
    status = models.CharField(max_length=12, choices=STATUS, default="PENDING")
    requested_by = models.ForeignKey(
        "auth.User", on_delete=models.PROTECT, related_name="+"
    )
    approved_by = models.ForeignKey(
        "auth.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    approved_at = models.DateTimeField(null=True)
    paid_by = models.ForeignKey(
        "auth.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    paid_at = models.DateTimeField(null=True)
    reference = models.CharField(max_length=100, null=True, unique=True)
    reason = models.CharField(max_length=200, blank=True)
    snapshot = models.JSONField()

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["property"],
                condition=models.Q(status__in=["PENDING", "APPROVED"]),
                name="one_reserved_landlord_payout",
            ),
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="positive_landlord_payout"
            ),
            models.CheckConstraint(
                condition=~models.Q(requested_by=models.F("approved_by")),
                name="independent_payout_approval",
            ),
            models.CheckConstraint(
                condition=~models.Q(status="PAID")
                | models.Q(
                    approved_by__isnull=False,
                    paid_by__isnull=False,
                    paid_at__isnull=False,
                    reference__isnull=False,
                ),
                name="document_paid_payout",
            ),
        ]
