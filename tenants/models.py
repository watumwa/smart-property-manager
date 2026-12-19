from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q

from core.models import TimeStampedModel
from properties.models import Unit


class Tenant(TimeStampedModel):
    full_name = models.CharField(max_length=160)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    identification_reference = models.CharField(max_length=100, blank=True)
    emergency_contact = models.CharField(max_length=160, blank=True)
    notes = models.TextField(blank=True)

    def __str__(self):
        return self.full_name


class Tenancy(TimeStampedModel):
    STATUS = [("ACTIVE", "Active"), ("ENDED", "Ended"), ("PENDING", "Pending")]
    tenant = models.ForeignKey(
        Tenant, on_delete=models.PROTECT, related_name="tenancies"
    )
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="tenancies")
    payment_reference = models.CharField(
        max_length=32,
        unique=True,
        null=True,
        blank=True,
        editable=False,
        help_text="Stable reference tenants include with rent payments.",
    )
    # Some legacy registers omit tenancy commencement dates. Keep these records
    # pending until the real date is confirmed; never invent a start date.
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    monthly_rent = models.DecimalField(
        max_digits=14, decimal_places=2, validators=[MinValueValidator(0)]
    )
    deposit_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    due_day = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(31)],
        help_text="Monthly billing day. Leave blank to use the move-in day.",
    )
    billing_mode = models.CharField(
        max_length=10,
        choices=[("ADVANCE", "At period start"), ("ARREARS", "After each period")],
        default="ADVANCE",
    )
    first_amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
    )
    recovery_from = models.DateField(null=True, blank=True, editable=False)
    grace_days = models.PositiveSmallIntegerField(
        default=0,
        validators=[MaxValueValidator(31)],
        help_text="Number of full days after the due date before penalties start.",
    )
    penalties_enabled = models.BooleanField(default=False)
    daily_late_fee = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(0)],
    )
    late_fee_cap = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0)],
        help_text="Optional maximum late fees for one monthly rent charge.",
    )
    status = models.CharField(max_length=20, choices=STATUS, default="ACTIVE")
    agreement_file = models.FileField(upload_to="agreements/", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["unit"],
                condition=Q(status="ACTIVE"),
                name="one_active_lease_per_unit",
            )
        ]
        indexes = [models.Index(fields=["status", "start_date"])]

    def __str__(self):
        return f"{self.tenant} - {self.unit}"

    @property
    def current_rent(self):
        from django.utils import timezone

        term = (
            self.terms.filter(effective_month__lte=timezone.localdate())
            .order_by("-effective_month")
            .first()
        )
        return term.monthly_rent if term else self.monthly_rent

    def clean(self):
        super().clean()
        if self.start_date and not self.due_day:
            self.due_day = self.start_date.day
        if self.end_date and self.start_date and self.end_date < self.start_date:
            raise ValidationError(
                {"end_date": "End date cannot be before move-in date."}
            )
        if self.penalties_enabled and (self.daily_late_fee or 0) <= Decimal("0.00"):
            raise ValidationError(
                {"daily_late_fee": "Enter a daily late fee when penalties are enabled."}
            )

    def save(self, *args, **kwargs):
        if self.start_date and not self.due_day:
            self.due_day = self.start_date.day
        super().save(*args, **kwargs)
        if not self.payment_reference:
            reference = f"SPM-{self.pk:06d}"
            type(self).objects.filter(
                pk=self.pk,
                payment_reference__isnull=True,
            ).update(payment_reference=reference)
            self.payment_reference = reference


class RentTerms(TimeStampedModel):
    tenancy = models.ForeignKey(Tenancy, on_delete=models.PROTECT, related_name="terms")
    effective_month = models.DateField()
    monthly_rent = models.DecimalField(max_digits=14, decimal_places=2)
    grace_days = models.PositiveSmallIntegerField()
    penalties_enabled = models.BooleanField()
    daily_late_fee = models.DecimalField(max_digits=14, decimal_places=2)
    late_fee_cap = models.DecimalField(
        max_digits=14, decimal_places=2, null=True, blank=True
    )

    class Meta:
        unique_together = ("tenancy", "effective_month")


class DepositEntry(TimeStampedModel):
    tenancy = models.ForeignKey(
        Tenancy, on_delete=models.PROTECT, related_name="deposits"
    )
    kind = models.CharField(
        max_length=10,
        choices=[
            ("RECEIPT", "Received"),
            ("REFUND", "Refund"),
            ("DEDUCTION", "Deduction"),
        ],
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    reference = models.CharField(max_length=80, unique=True)
    reason = models.CharField(max_length=255)
    actor = models.ForeignKey("auth.User", on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0), name="positive_deposit_event"
            )
        ]


class PortalAccount(TimeStampedModel):
    sms_phone = models.CharField(max_length=13, blank=True)
    tenancy = models.OneToOneField(
        Tenancy, on_delete=models.PROTECT, related_name="portal"
    )
    user = models.OneToOneField(
        "auth.User", on_delete=models.PROTECT, related_name="rental_account"
    )
    must_change = models.BooleanField(default=True)


class Notice(TimeStampedModel):
    user = models.ForeignKey(
        "auth.User", on_delete=models.CASCADE, related_name="rental_notices"
    )
    event = models.CharField(max_length=160)
    message = models.CharField(max_length=400)
    read_at = models.DateTimeField(null=True)

    class Meta:
        unique_together = ("user", "event")
        ordering = ("-pk",)


class ReminderSMS(TimeStampedModel):
    account = models.ForeignKey(PortalAccount, on_delete=models.PROTECT)
    day = models.DateField()
    phone = models.CharField(max_length=13)
    status = models.CharField(max_length=24, default="QUEUED", db_index=True)
    sid = models.CharField(max_length=64, blank=True)

    class Meta:
        unique_together = ("account", "day")
