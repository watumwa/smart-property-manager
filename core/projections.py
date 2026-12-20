"""Read-only schedule shared by the dashboard and rent forecast."""

from datetime import timedelta
from decimal import Decimal

from django.db.models import Prefetch, Q

from movein.services import SCHEDULED
from rent.periods import period
from rent.services import next_month_date
from tenants.models import RentTerms, Tenancy


def schedule(sites, today, end):
    leases = (
        Tenancy.objects.filter(
            Q(status="ACTIVE") | SCHEDULED, unit__property__in=sites, start_date__lte=end
        )
        .exclude(move_in__cancelled=True)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=today))
        .select_related("tenant", "unit__property")
        .prefetch_related(
            Prefetch(
                "terms",
                queryset=RentTerms.objects.order_by("-effective_month"),
                to_attr="schedule_terms",
            ),
            "rent_charges__allocations__payment",
            "payments__allocations",
            "payments__refunds",
        )
    )
    for lease in leases:
        credit = sum(
            (
                p.amount - p.refunded_amount - sum(a.allocated_amount for a in p.allocations.all())
                for p in lease.payments.all()
                if p.status == "VERIFIED"
            ),
            Decimal(0),
        )
        posted = {b.billing_month: b for b in lease.rent_charges.all()}
        for bill in sorted(posted.values(), key=lambda b: b.due_date):
            funded = sum(
                (
                    a.allocated_amount
                    for a in bill.allocations.all()
                    if a.payment.status == "VERIFIED"
                ),
                Decimal(0),
            )
            applied = min(max(0, credit), max(0, bill.amount - funded))
            credit -= applied
            if today < bill.due_date <= end:
                yield bill.due_date, lease, bill.amount, funded + applied, "Billed"
        month = today.replace(day=1)
        if lease.billing_mode == "ARREARS":
            month = (month - timedelta(days=1)).replace(day=1)
        cursor = max(lease.start_date.replace(day=1), lease.recovery_from or month)
        while cursor <= end:
            if cursor not in posted:
                values = period(lease, cursor, terms_history=lease.schedule_terms)
                if values:
                    due, amount = values["due_date"], values["amount"]
                    funded = min(max(credit, 0), amount)
                    credit -= funded
                    if today < due <= end:
                        yield due, lease, amount, funded, "Forecast"
            cursor = next_month_date(cursor, 1)
