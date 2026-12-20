from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from core.access import visible_properties

from .models import RentCharge


@login_required
def rent_list(request):
    charges = (
        RentCharge.objects.select_related(
            "tenancy__tenant",
            "tenancy__unit__property",
        )
        .prefetch_related("allocations", "late_fee_assessments__allocations")
        .filter(tenancy__unit__property__in=visible_properties(request.user))
    )
    from django.core.paginator import Paginator
    from django.db.models import Q
    q = request.GET.get("q", "").strip()
    state = request.GET.get("state","")
    if q:
        charges = charges.filter(Q(tenancy__tenant__full_name__icontains=q) |
            Q(tenancy__payment_reference__icontains=q) | Q(tenancy__unit__unit_number__icontains=q) |
            Q(tenancy__unit__property__name__icontains=q))
    if state in dict(RentCharge.STATUS):
        charges = charges.filter(status=state)
    page = Paginator(charges.order_by("-due_date","-pk"),25).get_page(request.GET.get("page"))
    return render(request, "rent/list.html", dict(charges=page, page=page, q=q, state=state, states=RentCharge.STATUS))


def month_grid(rows, month, today, params):
    """Build day links from the entire filtered month before paginating the detail list."""
    from calendar import Calendar
    from datetime import date, timedelta

    from .periods import next_month_date

    days = {}
    for day in Calendar().itermonthdates(month.year, month.month):
        days[day] = dict(date=day, current=day.month == month.month, events=[], rows=[])
    for row in rows:
        due = days[row["due"]]
        due["rows"].append(row)
        kind = "Forecast" if row["status"] == "Forecast" else row["timing"]
        due["events"].append(dict(kind=kind, row=row))
        grace = days.get(row["grace"])
        if grace and grace["current"] and row["grace"] != row["due"] and row["rent"]:
            grace["events"].append(dict(kind="Grace ends", row=row))
            grace["rows"].append(row)

    listing = params.get("view") == "list"
    selected = next((d for d in days.values() if d["current"] and
                     d["date"].isoformat() == params.get("day") and not listing), None)
    for day in days.values():
        day["events"].sort(key=lambda event: event["kind"] == "Grace ends")
    return dict(
        days=days.values(), weekdays="Mon Tue Wed Thu Fri Sat Sun".split(),
        today=today, listing=listing, selected=selected,
        previous_month=month - timedelta(days=1) if month > date(1900, 1, 1) else None,
        next_month=next_month_date(month, 1) if month < date(9900, 12, 1) else None,
    )


@login_required
def centre(request, mode):
    from datetime import date, timedelta

    from django.core.paginator import Paginator
    from django.db.models import Q
    from django.utils import timezone

    from payments.models import Payment
    from tenants.models import Tenancy

    from .periods import next_month_date, period

    today = timezone.localdate()
    props = visible_properties(request.user)
    leases = Tenancy.objects.filter(unit__property__in=props).select_related(
        "unit__property", "tenant"
    )
    q = request.GET.get("q", "").strip()
    prop = request.GET.get("property", "")
    if prop.isdecimal() and len(prop) < 18:
        leases = leases.filter(unit__property_id=int(prop))
    if q:
        leases = leases.filter(
            Q(tenant__full_name__icontains=q)
            | Q(unit__unit_number__icontains=q)
            | Q(payment_reference__icontains=q)
        )
    try:
        month = date.fromisoformat(request.GET.get("month", "") + "-01")
        if not 1900 <= month.year <= 9900:
            raise ValueError
    except ValueError:
        month = today.replace(day=1)
    rows = []

    def add(lease, due, rent, fees, grace, paid, forecast=False):
        if mode == "calendar" and due.replace(day=1) != month:
            return
        timing = (
            "Settled"
            if rent + fees == 0
            else "Upcoming"
            if due > today
            else "Due today"
            if due == today
            else "Grace"
            if today <= grace
            else "Overdue"
        )
        if mode == "arrears" and timing != "Overdue":
            return
        rows.append(
            dict(
                lease=lease,
                due=due,
                rent=rent,
                fees=fees,
                timing=timing,
                grace=grace,
                status="Forecast"
                if forecast
                else "Paid"
                if not rent + fees
                else "Partial"
                if paid
                else "Unpaid",
            )
        )

    charges = RentCharge.objects.filter(tenancy__in=leases).select_related(
        "tenancy__tenant", "tenancy__unit__property"
    )
    if mode == "calendar":
        charges = charges.filter(
            due_date__gte=month, due_date__lt=next_month_date(month, 1)
        )
    for bill in charges.prefetch_related(
        "allocations", "late_fee_assessments__allocations"
    ):
        paid = sum(a.allocated_amount for a in bill.allocations.all())
        fees = [f for f in bill.late_fee_assessments.all() if f.status == "ACTIVE"]
        fee_paid = sum(a.allocated_amount for f in fees for a in f.allocations.all())
        add(
            bill.tenancy,
            bill.due_date,
            max(0, bill.amount - paid),
            max(0, sum(f.amount for f in fees) - fee_paid),
            bill.grace_deadline,
            paid + fee_paid,
        )
    if mode == "calendar":
        for lease in leases.filter(status="ACTIVE", start_date__isnull=False):
            for key in [month, (month - timedelta(days=1)).replace(day=1)]:
                if lease.rent_charges.filter(billing_month=key).exists():
                    continue
                values = period(lease, key)
                if values and values["period_start"] >= today:
                    due = values["due_date"]
                    add(
                        lease,
                        due,
                        values["amount"],
                        0,
                        due + timedelta(days=values["grace_days_snapshot"]),
                        0,
                        True,
                    )
    rows.sort(key=lambda r: r["due"])
    grid = month_grid(rows, month, today, request.GET) if mode == "calendar" else {}
    details = grid["selected"]["rows"] if grid.get("selected") else rows
    pending = Payment.objects.filter(tenancy__in=leases, status="PENDING").count()
    return render(
        request,
        "rent/centre.html",
        dict(
            mode=mode,
            title={
                "arrears": "Arrears & penalties",
                "calendar": "Rent calendar",
                "collections": "Rent collection",
            }[mode],
            q=q,
            props=props,
            prop=prop,
            month=month,
            pending=pending,
            total=sum(
                r["rent"]
                for r in rows
                if r["due"] <= today and r["status"] != "Forecast"
            ),
            fees=sum(r["fees"] for r in rows),
            period_count=len(rows),
            page=Paginator(details, 25).get_page(request.GET.get("page")),
            **grid,
        ),
    )
