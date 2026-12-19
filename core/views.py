from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.db.models.functions import TruncMonth
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from core.access import visible_properties
from payments.models import Payment
from properties.models import Unit
from rent.periods import period
from rent.services import next_month_date
from tenants.models import Tenancy, Tenant

from .access import is_manager
from .reports import build


def upcoming_bills(properties, today):
    """Show posted principal and projected periods separately, including month ends."""
    end = today + timedelta(days=7)
    rows = []
    leases = (
        Tenancy.objects.filter(
            unit__property__in=properties,
            status="ACTIVE",
            start_date__isnull=False,
            start_date__lte=end,
        )
        .select_related("tenant", "unit__property")
        .prefetch_related("rent_charges__allocations")
    )
    for lease in leases:
        bills = {b.billing_month: b for b in lease.rent_charges.all()}
        for bill in bills.values():
            if today < bill.due_date <= end:
                remaining = bill.amount - sum(
                    a.allocated_amount for a in bill.allocations.all()
                )
                if remaining > 0:
                    rows.append((bill.due_date, lease, remaining, "Billed"))
        month = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        while month <= end:
            if (
                month not in bills
                and month >= lease.start_date.replace(day=1)
                and (not lease.recovery_from or month >= lease.recovery_from)
            ):
                values = period(lease, month)
                if values and today < values["due_date"] <= end:
                    rows.append(
                        (values["due_date"], lease, values["amount"], "Forecast")
                    )
            month = next_month_date(month, 1)
    return sorted(rows, key=lambda row: row[0])


def receipt_trend(properties, today):
    month = today.replace(day=1)
    months = [month]
    for _ in range(5):
        months.insert(0, (months[0] - timedelta(days=1)).replace(day=1))
    totals = {
        row["month"].date(): row["total"]
        for row in Payment.objects.filter(
            status="VERIFIED",
            tenancy__unit__property__in=properties,
            payment_date__date__range=(months[0], today),
        )
        .annotate(month=TruncMonth("payment_date"))
        .values("month")
        .annotate(total=Sum("amount"))
        .order_by("month")
    }
    return [(m, totals.get(m, Decimal(0))) for m in months]


@login_required
@never_cache
def dashboard(request):
    today = timezone.localdate()
    allowed_properties = visible_properties(request.user)
    summary = {"outstanding": Decimal(0), "late_fee_outstanding": Decimal(0)}
    books = build(
        allowed_properties,
        today.replace(day=1),
        today,
        is_manager(request.user),
        summary,
    )
    rent = books["rent"].footer
    receipts = books["methods"].footer
    billed, covered = rent[5:7]
    ageing = {
        "1–30": Decimal(0),
        "31–60": Decimal(0),
        "61–90": Decimal(0),
        "91+": Decimal(0),
    }
    for row in books["arrears"].rows:
        ageing[row[5]] += row[-1]
    # Review flags are generated from the source notes stored on imported units.
    # No uncertain source record is silently treated as a verified tenancy.
    spreadsheet_review_flags = []
    review_units = (
        Unit.objects.filter(
            property__in=allowed_properties,
            notes__contains="REVIEW:",
        )
        .select_related("property")
        .prefetch_related("tenancies__tenant")
        .order_by("property__name", "unit_number")
    )
    for unit in review_units:
        tenancy = next(iter(unit.tenancies.all()), None)
        source_notes, issue = unit.notes.split("REVIEW:", 1)
        spreadsheet_review_flags.append(
            {
                "property": unit.property.name,
                "unit_number": unit.unit_number,
                "listed_name": tenancy.tenant.full_name
                if tenancy
                else "No tenant name recorded",
                "source": source_notes.strip(),
                "issue": issue.strip(),
            }
        )

    trend = receipt_trend(allowed_properties, today)
    context = {
        "trend": trend,
        "peak": max(amount for _, amount in trend),
        "expiring": Tenancy.objects.filter(
            unit__property__in=allowed_properties,
            status="ACTIVE",
            end_date__range=(today, today + timedelta(days=30)),
        )
        .select_related("unit__property", "tenant")
        .order_by("end_date", "pk"),
        "manager": is_manager(request.user),
        "property_count": allowed_properties.count(),
        "unit_count": Unit.objects.filter(property__in=allowed_properties).count(),
        "occupied_count": Unit.objects.filter(
            property__in=allowed_properties,
            status="OCCUPIED",
        ).count(),
        "tenant_count": Tenant.objects.filter(
            tenancies__unit__property__in=allowed_properties
        )
        .distinct()
        .count(),
        **summary,
        "upcoming": upcoming_bills(allowed_properties, today),
        "overdue_count": len(books["arrears"].rows),
        "arrears": books["arrears"].footer[-1],
        "ageing": ageing,
        "month": today,
        "billed": billed,
        "covered": covered,
        "rate": round(100 * covered / billed, 1) if billed else None,
        "received": receipts[-1],
        "rent_received": receipts[2],
        "fees_received": receipts[3],
        "credit": receipts[4],
        "methods": books["methods"].rows,
        "portfolio": books.get("portfolio"),
        "statement": books.get("statement"),
        "vacant": sum(1 for u in books["occupancy"].rows if u[2] == "Vacant"),
        "recent_payments": Payment.objects.filter(
            status="VERIFIED",
            tenancy__unit__property__in=allowed_properties,
        )
        .select_related("tenancy__tenant")
        .order_by("-verified_at")[:8],
        "spreadsheet_review_flags": spreadsheet_review_flags,
    }
    return render(request, "core/dashboard.html", context)
