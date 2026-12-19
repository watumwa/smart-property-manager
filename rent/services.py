import calendar
from datetime import date, timedelta
from decimal import Decimal

from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from operations.models import AuditLog
from tenants.models import Tenancy

from .models import LateFeeAssessment, RentCharge


def safe_due_date(year, month, day):
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def next_month_date(value, anchor_day):
    year = value.year + (value.month == 12)
    month = (value.month % 12) + 1
    return safe_due_date(year, month, anchor_day)


@transaction.atomic
def generate_charge_for_tenancy(tenancy, billing_month):
    billing_month = billing_month.replace(day=1)
    if not tenancy.start_date or tenancy.status != "ACTIVE":
        return None, False
    from .periods import period

    tenancy = Tenancy.objects.select_for_update().get(pk=tenancy.pk)
    if tenancy.status != "ACTIVE" or not tenancy.start_date:
        return None, False
    if tenancy.recovery_from and billing_month < tenancy.recovery_from:
        return None, False
    values = period(tenancy, billing_month)
    if not values:
        return None, False
    charge, was_created = RentCharge.objects.get_or_create(
        tenancy=tenancy, billing_month=billing_month, defaults=values
    )

    # Apply verified advance payments only after the new charge exists.
    from payments.services import allocate_available_credit

    allocate_available_credit(tenancy)
    return charge, was_created


@transaction.atomic
def generate_monthly_charges(billing_month=None):
    billing_month = (billing_month or timezone.localdate()).replace(day=1)
    next_month = next_month_date(billing_month, 1)
    created = []
    active_tenancies = (
        Tenancy.objects.select_related("unit", "tenant")
        .filter(status="ACTIVE", start_date__isnull=False, start_date__lt=next_month)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=billing_month))
    )
    for tenancy in active_tenancies:
        charge, was_created = generate_charge_for_tenancy(tenancy, billing_month)
        if was_created:
            created.append(charge)
    return created


def _principal_paid_before(charge, assessment_date):
    return charge.allocations.filter(
        payment__status="VERIFIED",
        payment__payment_date__date__lt=assessment_date,
    ).aggregate(value=models.Sum("allocated_amount"))["value"] or Decimal("0.00")


def principal_outstanding_on_late_day(charge, assessment_date):
    """Return principal outstanding when a late day begins.

    A payment made on the assessment date still counts as payment during a late
    day. Payments dated before that day prevent the assessment.
    """
    return max(
        Decimal("0.00"),
        charge.amount - _principal_paid_before(charge, assessment_date),
    )


@transaction.atomic
def reconcile_late_fees_for_charge(charge):
    """Reverse fees that a subsequently verified earlier payment invalidates."""
    charge = RentCharge.objects.select_for_update().get(pk=charge.pk)
    reversed_count = 0
    for assessment in charge.late_fee_assessments.select_for_update().filter(
        status="ACTIVE"
    ):
        if principal_outstanding_on_late_day(charge, assessment.assessment_date) > 0:
            continue
        assessment.status = "REVERSED"
        assessment.changed_at = timezone.now()
        assessment.change_reason = (
            "Automatically reversed after an earlier payment was verified."
        )
        assessment.save(
            update_fields=["status", "changed_at", "change_reason", "updated_at"]
        )
        reversed_count += 1
        AuditLog.objects.create(
            action="AUTO_REVERSE_LATE_FEE",
            model_name="LateFeeAssessment",
            record_id=str(assessment.pk),
            details={
                "rent_charge_id": charge.pk,
                "assessment_date": str(assessment.assessment_date),
                "amount": str(assessment.amount),
            },
        )
    charge.refresh_status()
    return reversed_count


@transaction.atomic
def assess_late_fees(as_of_date=None, tenancy=None):
    """Post at most one fee per charge/day and safely backfill missed days."""
    as_of_date = as_of_date or timezone.localdate()
    created = []
    charges = (
        RentCharge.objects.select_for_update()
        .select_related("tenancy")
        .filter(
            penalties_enabled_snapshot=True,
            daily_late_fee_snapshot__gt=0,
            due_date__lt=as_of_date,
        )
    )
    if tenancy:
        charges = charges.filter(tenancy=tenancy)
    for charge in charges.order_by("tenancy_id", "pk"):
        cutoff = min(as_of_date, charge.tenancy.end_date or as_of_date)
        first_penalty_date = charge.grace_deadline + timedelta(days=1)
        if first_penalty_date > as_of_date:
            continue

        active_total = charge.late_fee_assessments.exclude(status="REVERSED").aggregate(
            total=models.Sum("amount")
        )["total"] or Decimal(0)
        assessed = set(
            charge.late_fee_assessments.values_list("assessment_date", flat=True)
        )
        receipts = list(
            charge.allocations.filter(
                payment__status="VERIFIED", payment__payment_date__isnull=False
            )
            .values_list("payment__payment_date", "allocated_amount")
            .order_by("-payment__payment_date")
        )
        principal = charge.amount
        assessment_date = first_penalty_date
        while assessment_date <= cutoff:
            while receipts and timezone.localdate(receipts[-1][0]) < assessment_date:
                principal -= receipts.pop()[1]
            if principal <= 0:
                break
            if assessment_date in assessed:
                assessment_date += timedelta(days=1)
                continue

            amount = charge.daily_late_fee_snapshot
            if charge.late_fee_cap_snapshot is not None:
                remaining_cap = charge.late_fee_cap_snapshot - active_total
                if remaining_cap <= 0:
                    break
                amount = min(amount, remaining_cap)

            assessment = LateFeeAssessment.objects.create(
                rent_charge=charge,
                assessment_date=assessment_date,
                amount=amount,
            )
            active_total += amount
            created.append(assessment)
            AuditLog.objects.create(
                action="ASSESS_LATE_FEE",
                model_name="LateFeeAssessment",
                record_id=str(assessment.pk),
                details={
                    "rent_charge_id": charge.pk,
                    "tenancy_id": charge.tenancy_id,
                    "assessment_date": str(assessment_date),
                    "amount": str(amount),
                },
            )
            assessment_date += timedelta(days=1)
        charge.refresh_status()
    return created
