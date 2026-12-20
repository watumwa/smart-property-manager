"""Read-only portfolio analysis. Monetary values are Decimal UGX."""

from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum, Prefetch
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from operations.models import CommissionTerm, Expense
from payments.models import Payment
from properties.models import Unit
from rent.models import RentCharge
from .projections import schedule
from rent.services import next_month_date
from tenants.models import Tenancy, RentTerms

from .access import is_manager
from .exports import download
from .reports import Filters, Table, ZERO, payment_rows

# Key, label and chart columns. Exports use exactly the same scoped rows.
VIEWS = {
    "collections": ("Expected vs collected", 0, (1, 2)),
    "profit": ("Property profitability", 0, (1, 3, 4)),
    "reliability": ("Tenant payment reliability", 0, (2, 3, 4)),
    "vacancy": ("Vacancy loss", 0, (4,)),
    "collectors": ("Collector rankings", 1, (3, 4)),
    "ending": ("Upcoming lease expiries", 0, (4,)),
    "forecast": ("Six-month rent forecast", 0, (2, 3, 4)),
    "investment": ("Landlord returns", 0, (2, 5)),
}
MANAGER_ONLY = {"profit", "collectors", "investment"}
SNAPSHOTS = {"vacancy", "ending", "forecast"}


class Analysis(Table):
    @property
    def title(self):
        return VIEWS[self.key][0]


class InsightFilters(Filters):
    capital = forms.DecimalField(
        label="Invested capital (UGX)", required=False, min_value=1, max_digits=18, decimal_places=2
    )

    def __init__(self, request):
        super().__init__(request)
        self.data["report"] = request.GET.get("report", "collections")
        if not request.GET.get("start"):
            start = timezone.localdate().replace(day=1)
            for _ in range(5):
                start = (start - timedelta(days=1)).replace(day=1)
            self.data["start"] = start.isoformat()
        manager = is_manager(request.user)
        self.fields["report"].choices = [
            (key, label)
            for key, (label, _, _) in VIEWS.items()
            if manager or key not in MANAGER_ONLY
        ]
        if not manager:
            del self.fields["capital"]

    def clean(self):
        data = super().clean()
        if data.get("start") and data.get("end") and (data["end"] - data["start"]).days > 3660:
            self.add_error("start", "Select up to ten years at a time.")
        if (
            data.get("capital")
            and data.get("report") == "investment"
            and not (data.get("landlord") or data.get("property"))
        ):
            self.add_error("capital", "Select one landlord or property for the capital entered.")
        return data


def percentage(value, total):
    if not total:
        return "—"
    return (100 * Decimal(value) / total).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def monthly_and_tenants(sites, start, end, today):
    months = defaultdict(lambda: [ZERO, ZERO, ZERO])
    month = start.replace(day=1)
    while month <= end:
        months[month]
        if (month.year, month.month) == (end.year, end.month):
            break
        month = next_month_date(month, 1)
    tenants = {}
    bills = (
        RentCharge.objects.filter(tenancy__unit__property__in=sites, due_date__range=(start, end))
        .select_related("tenancy__tenant")
        .prefetch_related("allocations__payment")
    )
    for bill in bills:
        row = months[bill.due_date.replace(day=1)]
        row[0] += bill.amount
        paid = ZERO
        on_time = ZERO
        for allocation in bill.allocations.all():
            p = allocation.payment
            if p.status != "VERIFIED":
                continue
            paid += allocation.allocated_amount
            if p.payment_date and timezone.localdate(p.payment_date) <= bill.due_date:
                on_time += allocation.allocated_amount
        row[1] += paid
        if bill.amount <= 0 or bill.due_date > today:
            continue
        t = bill.tenancy.tenant
        counts = tenants.setdefault(t.pk, [f"{t.full_name} · #{t.pk}", 0, 0, 0, 0, ZERO])
        counts[1] += 1
        counts[2 if on_time >= bill.amount else 3 if paid >= bill.amount else 4] += 1
        counts[5] += max(ZERO, bill.amount - paid)
    for stamp, amount in Payment.objects.filter(
        tenancy__unit__property__in=sites, status="VERIFIED", payment_date__date__range=(start, end)
    ).values_list("payment_date", "amount"):
        months[timezone.localdate(stamp).replace(day=1)][2] += amount
    yield Analysis(
        "collections",
        "Posted rent by due month versus verified rent applied to those bills to date. Gross receipts use payment dates and include advances and penalties.",
        ["Month", "Rent billed", "Rent covered", "Still due", "Coverage %", "Gross receipts"],
        [
            [m.strftime("%b %Y"), due, paid, due - paid, percentage(paid, due), received]
            for m, (due, paid, received) in sorted(months.items())
        ],
        (1, 2, 3, 5),
    )
    yield Analysis(
        "reliability",
        "Rent bills due through today. On time means fully paid by the due date. Partial bills remain open. Late includes undated settlements.",
        ["Tenant", "Bills", "On time", "Late", "Open", "Outstanding", "On time %"],
        [
            row + [percentage(row[2], row[1])]
            for row in sorted(tenants.values(), key=lambda x: (-x[5], x[0]))
        ],
        (1, 2, 3, 4, 5),
    )


def owner_results(sites, start, end, capital):
    totals = {
        s.pk: [s, ZERO, ZERO, ZERO, ZERO]
        for s in sites.select_related("landlord").order_by("name", "pk")
    }
    by_month = defaultdict(Decimal)
    for payment in payment_rows(sites, start, end).filter(status="VERIFIED"):
        key = payment.tenancy.unit.property_id
        month = timezone.localdate(payment.payment_date).replace(day=1)
        for a in payment.allocations.all():
            totals[key][1 if a.rent_charge_id else 2] += a.allocated_amount
            if a.rent_charge_id:
                by_month[key, month] += a.allocated_amount
    terms = defaultdict(list)
    for term in CommissionTerm.objects.filter(property__in=sites).order_by("-effective_month"):
        terms[term.property_id].append(term)
    for (key, month), rent in by_month.items():
        term = next((t for t in terms[key] if t.effective_month <= month), None)
        if term:
            totals[key][4] += (rent * term.percent / 100).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
    for row in (
        Expense.objects.filter(property__in=sites, incurred_on__range=(start, end), status="PAID")
        .values("property_id")
        .annotate(cost=Sum("amount"))
        .order_by()
    ):
        totals[row["property_id"]][3] = row["cost"]
    properties, owners = [], {}
    for site, rent, fees, cost, commission in totals.values():
        net = rent + fees - cost
        properties.append([site.name, rent, fees, cost, net, percentage(net, rent + fees)])
        owner = owners.setdefault(
            site.landlord_id, [site.landlord.full_name, 0, ZERO, ZERO, ZERO, ZERO]
        )
        owner[1] += 1
        owner[2] += rent + fees
        owner[3] += cost
        owner[4] += commission
        owner[5] += net - commission
    yield Analysis(
        "profit",
        "Verified allocations by receipt date less paid expenses by incurred date, before management commission. Excludes deposits, unused credit, financing and taxes.",
        ["Property", "Rent", "Penalties", "Expenses", "Operating net", "Margin %"],
        properties,
        (1, 2, 3, 4),
    )
    yield Analysis(
        "investment",
        "Current ownership. Net after paid expenses and contracted rent commission (zero if unset). Return is period net / supplied capital, not annualised. Excludes appreciation.",
        [
            "Landlord",
            "Properties",
            "Income",
            "Expenses",
            "Commission",
            "Period net",
            "Capital",
            "Return %",
        ],
        [r + [capital or "—", percentage(r[5], capital)] for r in owners.values()],
        (1, 2, 3, 4, 5),
    )


def vacancy(sites):
    available = Unit.objects.filter(property__in=sites, property__status="ACTIVE", status="VACANT")
    booked = set(
        Tenancy.objects.filter(
            unit__in=available, status="PENDING", move_in__cancelled=False
        ).values_list("unit_id", flat=True)
    )
    rows = {}
    for unit in available.select_related("property").order_by("property__name", "pk"):
        row = rows.setdefault(unit.property_id, [unit.property.name, 0, 0, ZERO, ZERO])
        row[1] += 1
        row[2] += int(unit.pk in booked)
        row[3] += unit.monthly_rent
        if unit.pk not in booked:
            row[4] += unit.monthly_rent
    return Analysis(
        "vacancy",
        "Monthly listed rent of currently vacant units. Open loss excludes reservations and units under maintenance. This is an estimate at today's occupancy.",
        ["Property", "Vacant", "Reserved", "Vacant rent", "Open loss"],
        list(rows.values()),
        (1, 2, 3, 4),
    )


def collectors(sites, start, end):
    qs = (
        Payment.objects.filter(
            tenancy__unit__property__in=sites,
            method="CASH",
            recorded_by__staff_profile__role="COLLECTOR",
            created_at__date__range=(start, end),
            status__in=["PENDING", "VERIFIED"],
        )
        .values("recorded_by__username")
        .annotate(
            receipts=Count("id"),
            confirmed=Sum("amount", filter=Q(status="VERIFIED"), default=ZERO),
            pending=Sum("amount", filter=Q(status="PENDING"), default=ZERO),
            unsubmitted=Sum("amount", filter=Q(handover_item__isnull=True), default=ZERO),
        )
        .order_by("-confirmed", "recorded_by__username")
    )
    return Analysis(
        "collectors",
        "Cash recorded during the period by current collectors. Ranked by verified amount. Unsubmitted amounts overlap verified or pending receipts.",
        ["Rank", "Collector", "Receipts", "Verified", "Pending", "Unsubmitted"],
        [
            [
                i,
                r["recorded_by__username"],
                r["receipts"],
                r["confirmed"],
                r["pending"],
                r["unsubmitted"],
            ]
            for i, r in enumerate(qs, 1)
        ],
        (2, 3, 4, 5),
    )


def ending(sites, today):
    leases = (
        Tenancy.objects.filter(
            unit__property__in=sites,
            status="ACTIVE",
            end_date__range=(today, today + timedelta(days=90)),
        )
        .select_related("tenant", "unit__property")
        .order_by("end_date", "pk")
        .prefetch_related(
            Prefetch(
                "terms",
                queryset=RentTerms.objects.filter(effective_month__lte=today).order_by(
                    "-effective_month"
                ),
                to_attr="current_terms",
            )
        )
    )
    return Analysis(
        "ending",
        "Active agreements ending in the next 90 days. Review renewals before the final day.",
        ["Tenant", "Property", "Unit", "End date", "Days left", "Monthly rent"],
        [
            [
                l.tenant.full_name,
                l.unit.property.name,
                l.unit.unit_number,
                l.end_date,
                (l.end_date - today).days,
                l.current_terms[0].monthly_rent if l.current_terms else l.monthly_rent,
            ]
            for l in leases
        ],
        (5,),
    )


def forecast(sites, today):

    month = next_month_date(today.replace(day=1), 1)
    rows = {}
    for _ in range(6):
        rows[month] = [month.strftime("%b %Y"), 0, ZERO, ZERO, ZERO]
        month = next_month_date(month, 1)
    for due, lease, amount, funded, kind in schedule(sites, today, month - timedelta(days=1)):
        row = rows.get(due.replace(day=1))
        if row:
            row[1] += 1
            row[2] += amount
            row[3] += funded
            row[4] += amount - funded
    return Analysis(
        "forecast",
        "Next six calendar months by due date. Includes scheduled move-ins and rent changes. Assumes full collection, no renewals and no new leases. Excludes penalties.",
        ["Month", "Bills", "Scheduled rent", "Already funded", "To collect"],
        list(rows.values()),
        (1, 2, 3, 4),
    )


def analyses(sites, start, end, manager, capital=None, selected=None):
    today = timezone.localdate()

    def requested(*keys):
        return not selected or selected in keys

    if requested("collections", "reliability"):
        yield from monthly_and_tenants(sites, start, end, today)
    if requested("vacancy"):
        yield vacancy(sites)
    if requested("ending"):
        yield ending(sites, today)
    if requested("forecast"):
        yield forecast(sites, today)
    if manager:
        if requested("collectors"):
            yield collectors(sites, start, end)
        if requested("profit", "investment"):
            yield from owner_results(sites, start, end, capital)


@login_required
@require_GET
@never_cache
def insights(request):
    form = InsightFilters(request)
    if not form.is_valid():
        return render(request, "core/insights.html", {"form": form}, status=400)
    data = form.cleaned_data
    key = data["report"]
    fmt = request.GET.get("export")
    reports = {
        r.key: r
        for r in analyses(
            form.properties(),
            data["start"],
            data["end"],
            is_manager(request.user),
            data.get("capital") if key == "investment" else None,
            None if fmt == "workbook" else key,
        )
    }
    report = reports[key]
    scope = (
        " / ".join(str(data[k]) for k in ("landlord", "property") if data[k])
        or "All accessible properties"
    )
    dates = f"{data['start']:%d %b %Y} – {data['end']:%d %b %Y}"
    stamp = f"{timezone.localtime():%d %b %Y %H:%M %Z}"
    if fmt:
        return download(fmt, reports, report, scope, dates, stamp)
    page = Paginator(report.rows, 25).get_page(request.GET.get("page"))
    _, label, metrics = VIEWS[key]
    chart = list(page)[:8]
    peak = max((abs(row[i]) for row in chart for i in metrics), default=0) or 1
    bars = [
        (
            row[label],
            [(report.columns[i], row[i], round(abs(row[i]) * 100 / peak, 1)) for i in metrics],
        )
        for row in chart
    ]
    return render(
        request,
        "core/insights.html",
        dict(
            form=form,
            report=report,
            page=page,
            scope=scope,
            period=stamp if key in SNAPSHOTS else dates,
            bars=bars,
            legend=[report.columns[i] for i in metrics],
        ),
    )
