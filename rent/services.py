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
    due_date = safe_due_date(
        billing_month.year,
        billing_month.month,
        tenancy.due_day or tenancy.start_date.day,
    )
    if due_date < tenancy.start_date:
        return None, False
    if tenancy.end_date and due_date > tenancy.end_date:
        return None, False

    following_due_date = next_month_date(
        due_date,
        tenancy.due_day or tenancy.start_date.day,
    )
    period_end = following_due_date - timedelta(days=1)
    if tenancy.end_date:
        period_end = min(period_end, tenancy.end_date)

    charge, was_created = RentCharge.objects.get_or_create(
        tenancy=tenancy,
        billing_month=billing_month,
        defaults={
            "period_start": due_date,
            "period_end": period_end,
            "amount": tenancy.monthly_rent,
            "due_date": due_date,
            "grace_days_snapshot": tenancy.grace_days,
            "penalties_enabled_snapshot": tenancy.penalties_enabled,
            "daily_late_fee_snapshot": tenancy.daily_late_fee,
            "late_fee_cap_snapshot": tenancy.late_fee_cap,
        },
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
    return (
        charge.allocations.filter(
            payment__status="VERIFIED",
            payment__payment_date__date__lt=assessment_date,
        ).aggregate(value=models.Sum("allocated_amount"))["value"]
        or Decimal("0.00")
    )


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
def assess_late_fees(as_of_date=None):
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
    for charge in charges:
        first_penalty_date = charge.grace_deadline + timedelta(days=1)
        if first_penalty_date > as_of_date:
            continue

        active_total = charge.late_fee_total
        assessment_date = first_penalty_date
        while assessment_date <= as_of_date:
            if charge.late_fee_assessments.filter(
                assessment_date=assessment_date
            ).exists():
                assessment_date += timedelta(days=1)
                continue
            if principal_outstanding_on_late_day(charge, assessment_date) <= 0:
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
