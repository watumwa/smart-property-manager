from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator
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
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="tenancies")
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
    monthly_rent = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(0)])
    deposit_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    due_day = models.PositiveSmallIntegerField(
        default=5,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(31)],
        help_text="Monthly billing day. Leave blank to use the move-in day.",
    )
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
        indexes = [models.Index(fields=["status", "start_date"])]

    def __str__(self):
        return f"{self.tenant} - {self.unit}"

    def clean(self):
        super().clean()
        if self.start_date and not self.due_day:
            self.due_day = self.start_date.day
        if self.end_date and self.start_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "End date cannot be before move-in date."})
        if self.penalties_enabled and self.daily_late_fee <= Decimal("0.00"):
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
