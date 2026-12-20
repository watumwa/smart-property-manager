from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from tenants.models import RentTerms, Tenancy

from .services import generate_charge_for_tenancy, next_month_date, safe_due_date


def terms_for(lease, month, terms_history=None):
    if not lease.recovery_from or month < lease.recovery_from:
        return lease
    if terms_history is None:
        terms = lease.terms.filter(effective_month__lte=month).order_by("-effective_month").first()
    else:
        # Projection callers prefetch terms in descending effective date order.
        terms = next((t for t in terms_history if t.effective_month <= month), None)
    if not terms:
        raise ValueError("Historical rent terms are missing")
    return terms


def snapshot(lease, month, amount):
    return RentTerms.objects.create(
        tenancy=lease,
        effective_month=month,
        monthly_rent=amount,
        grace_days=lease.grace_days,
        penalties_enabled=lease.penalties_enabled,
        daily_late_fee=lease.daily_late_fee,
        late_fee_cap=lease.late_fee_cap,
    )


def period(lease, month, *, terms_history=None):
    anchor = lease.due_day or lease.start_date.day
    start = safe_due_date(month.year, month.month, anchor)
    initial = month == lease.start_date.replace(day=1)
    if initial and lease.recovery_from == month and lease.first_amount is not None:
        start = lease.start_date
    if start < lease.start_date or (lease.end_date and start > lease.end_date):
        return None
    following = next_month_date(start, anchor)
    end = following - timedelta(days=1)
    if lease.end_date:
        end = min(end, lease.end_date)
    due = start if lease.billing_mode == "ADVANCE" else end + timedelta(days=1)
    terms = terms_for(lease, month, terms_history)
    amount = (
        lease.first_amount
        if initial and lease.first_amount is not None
        else terms.monthly_rent
    )
    return dict(
        period_start=start,
        period_end=end,
        due_date=due,
        amount=amount,
        grace_days_snapshot=terms.grace_days,
        penalties_enabled_snapshot=terms.penalties_enabled,
        daily_late_fee_snapshot=terms.daily_late_fee,
        late_fee_cap_snapshot=terms.late_fee_cap,
    )


def missing(lease, today):
    month = lease.recovery_from or today.replace(day=1)
    existing = set(lease.rent_charges.values_list("billing_month", flat=True))
    while month <= today and (not lease.end_date or month <= lease.end_date):
        if month not in existing:
            values = period(lease, month)
            if values and values["period_start"] <= today:
                yield month, values
        month = next_month_date(month, 1)


@transaction.atomic
def recover(today=None, preview=False):
    today = today or timezone.localdate()
    if not preview:
        from movein.services import activate_due
        activate_due(today)
    rows = []
    for lease in (
        Tenancy.objects.select_for_update()
        .filter(status="ACTIVE", start_date__lte=today)
        .order_by("pk")
    ):
        for month, values in missing(lease, today):
            if preview or generate_charge_for_tenancy(lease, month)[1]:
                rows.append((lease.pk, month, values["due_date"], values["amount"]))
    return rows
