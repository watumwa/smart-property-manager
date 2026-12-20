"""One set of scoped, read-only report rows for HTML, PDF and Excel."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from operations.accounts import accounts
from operations.models import Expense, LandlordPayout
from payments.models import Payment
from properties.models import Landlord, Property, Unit
from rent.models import RentCharge
from tenants.models import DepositEntry, Tenancy

from .access import is_manager, visible_properties

ZERO = Decimal("0.00")
TITLES = {
    "portfolio": "Property performance",
    "rent": "Rent roll",
    "daily": "Daily collections",
    "monthly": "Monthly collections",
    "methods": "Payment methods",
    "payments": "Tenant payment history",
    "arrears": "Arrears ageing",
    "fees": "Penalties and waivers",
    "deposits": "Deposit balances",
    "movements": "Deposit transactions",
    "occupancy": "Occupancy and vacancy",
    "expenses": "Paid expenses",
    "statement": "Landlord statement",
    "balances": "Landlord balances",
    "commissions": "Management commissions",
    "payouts": "Landlord payouts",
}
MANAGEMENT = {
    "balances",
    "commissions",
    "payouts",
    "expenses",
    "statement",
    "portfolio",
    "movements",
    "deposits",
}
CURRENT = {"vacancy", "forecast", "ending", "balances", "arrears", "occupancy", "deposits"}


class Filters(forms.Form):
    landlord = forms.ModelChoiceField(
        queryset=Landlord.objects.none(), required=False, empty_label="All landlords"
    )
    property = forms.ModelChoiceField(
        queryset=Property.objects.none(), required=False, empty_label="All properties"
    )
    start = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    end = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    report = forms.ChoiceField(choices=[])

    def __init__(self, request):
        today = timezone.localdate()
        manager = is_manager(request.user)
        params = request.GET.copy()
        params.setdefault("start", today.replace(day=1).isoformat())
        params.setdefault("end", today.isoformat())
        params.setdefault("report", "portfolio" if manager else "rent")
        super().__init__(params)
        scope = visible_properties(request.user)
        self.fields["landlord"].queryset = Landlord.objects.filter(
            pk__in=scope.values("landlord_id")
        ).order_by("full_name")
        self.fields["property"].queryset = scope.order_by("name")
        self.fields["report"].choices = [
            (k, v) for k, v in TITLES.items() if manager or k not in MANAGEMENT
        ]

    def clean(self):
        d = super().clean()
        if (
            d.get("property")
            and d.get("landlord")
            and d["property"].landlord_id != d["landlord"].pk
        ):
            self.add_error("property", "Select a property belonging to this landlord.")
        if d.get("start") and d.get("end") and d["start"] > d["end"]:
            self.add_error("end", "The end date must be on or after the start date.")
        return d

    def properties(self):
        qs = self.fields["property"].queryset
        for field, key in [("property", "pk"), ("landlord", "landlord_id")]:
            if value := self.cleaned_data.get(field):
                qs = qs.filter(**{key: value.pk})
        return qs


@dataclass
class Table:
    key: str
    note: str
    columns: list
    rows: list
    totals: tuple

    @property
    def title(self):
        return TITLES[self.key]

    @property
    def footer(self):
        return [
            "Total"
            if i == 0
            else sum((r[i] for r in self.rows), ZERO)
            if i in self.totals
            else ""
            for i in range(len(self.columns))
        ]


def table(key, note, columns, rows, *totals):
    return Table(key, note, columns.split("|"), list(rows), totals)


def payment_rows(properties, start, end):
    return (
        Payment.objects.filter(
            tenancy__unit__property__in=properties,
            payment_date__date__range=(start, end),
        )
        .select_related("tenancy__unit__property", "tenancy__tenant")
        .prefetch_related("allocations", "refunds")
        .order_by("payment_date", "pk")
    )


def identity(lease):
    return [lease.unit.property.name, lease.unit.unit_number, lease.tenant.full_name]


def day(stamp):
    return timezone.localdate(stamp)


def build(properties, start, end, manager, summary=None):
    today = timezone.localdate()
    leases = Tenancy.objects.filter(unit__property__in=properties)
    result = {}

    def add(t):
        result[t.key] = t

    portfolio = {
        p.pk: dict(
            name=p.name,
            owner=p.landlord.full_name,
            billed=ZERO,
            covered=ZERO,
            received=ZERO, refunded=ZERO,
            rent=ZERO,
            fees=ZERO,
            cost=ZERO,
            held=ZERO,
            arrears=ZERO,
        )
        for p in properties.select_related("landlord")
    }
    units = Unit.objects.filter(property__in=properties).select_related("property")
    add(
        table(
            "occupancy",
            "Current unit status. Listed rent is the unit default for a new agreement.",
            "Property|Unit|Status|Listed rent",
            (
                [u.property.name, u.unit_number, u.get_status_display(), u.monthly_rent]
                for u in units
            ),
            3,
        )
    )
    groups = {
        key: defaultdict(lambda: [0, ZERO, ZERO, ZERO, ZERO, ZERO])
        for key in ("daily", "monthly", "methods")
    }
    history = []
    for p in payment_rows(properties, start, end):
        date = day(p.payment_date)
        verified = p.status == "VERIFIED"
        allocations = list(p.allocations.all()) if verified else []
        rent = sum((a.allocated_amount for a in allocations if a.rent_charge_id), ZERO)
        fees = sum((a.allocated_amount for a in allocations if a.late_fee_id), ZERO)
        credit = p.amount - rent - fees - p.refunded_amount if verified else ZERO
        history.append(
            [
                date,
                *identity(p.tenancy),
                p.display_reference,
                p.get_method_display(),
                p.get_status_display(),
                p.amount,
                p.amount if verified else ZERO,
            ]
        )
        if not verified:
            continue
        row = portfolio[p.tenancy.unit.property_id]
        row["received"] += p.amount
        row["refunded"] += p.refunded_amount
        row["rent"] += rent
        row["fees"] += fees
        for key, bucket in [
            ("daily", date),
            ("monthly", date.strftime("%Y-%m")),
            ("methods", p.get_method_display()),
        ]:
            dest = groups[key][bucket]
            for i, value in enumerate([1, rent, fees, credit, p.amount, p.refunded_amount]):
                dest[i] += value
    add(
        table(
            "payments",
            "By receipt date. Only the verified column contributes to collections.",
            "Received|Property|Unit|Tenant|Reference|Method|Status|Amount|Verified",
            history,
            8,
        )
    )
    for key, title in [("daily", "Date"), ("monthly", "Month"), ("methods", "Method")]:
        add(
            table(
                key,
                "Verified receipts by payment date, split by current allocation. Deposits are separate.",
                title + "|Receipts|Rent|Penalties|Credit|Gross received|Refunded",
                ([k, *v] for k, v in sorted(groups[key].items())),
                6,
                1,
                2,
                3,
                4,
                5,
            )
        )
    rentroll, arrears, penalties = [], [], []
    bills = (
        RentCharge.objects.filter(tenancy__in=leases, due_date__lte=max(end, today))
        .select_related("tenancy__tenant", "tenancy__unit__property")
        .prefetch_related(
            "allocations__payment", "late_fee_assessments__allocations__payment"
        )
        .order_by("due_date", "pk")
    )

    def paid(item):
        return sum(
            (
                a.allocated_amount
                for a in item.allocations.all()
                if a.payment.status == "VERIFIED"
            ),
            ZERO,
        )

    for bill in bills:
        row = portfolio[bill.tenancy.unit.property_id]
        unit = identity(bill.tenancy)
        allocated = paid(bill)
        remaining = bill.amount - allocated
        fee_balance = ZERO
        for f in bill.late_fee_assessments.all():
            collected = paid(f)
            balance = f.amount - collected if f.status == "ACTIVE" else ZERO
            fee_balance += balance
            if start <= f.assessment_date <= end:
                penalties.append(
                    [
                        f.assessment_date,
                        *unit,
                        f.get_status_display(),
                        f.amount,
                        f.amount if f.status == "WAIVED" else ZERO,
                        collected,
                        balance,
                    ]
                )
        if summary is not None and bill.due_date <= today:
            summary["outstanding"] += remaining + fee_balance
            summary["late_fee_outstanding"] += fee_balance
        if start <= bill.due_date <= end:
            row["billed"] += bill.amount
            row["covered"] += allocated
            rentroll.append(
                [
                    *unit,
                    bill.due_date,
                    bill.grace_deadline,
                    bill.amount,
                    allocated,
                    remaining,
                    fee_balance,
                ]
            )
        if bill.grace_deadline < today and remaining + fee_balance > 0:
            days = (today - bill.grace_deadline).days
            band = (
                "1–30"
                if days <= 30
                else "31–60"
                if days <= 60
                else "61–90"
                if days <= 90
                else "91+"
            )
            arrears.append(
                [
                    *unit,
                    bill.due_date,
                    days,
                    band,
                    remaining,
                    fee_balance,
                    remaining + fee_balance,
                ]
            )
            row["arrears"] += remaining + fee_balance
    add(
        table(
            "rent",
            "Posted bills due in the selected period. Paid and open amounts reflect current allocations.",
            "Property|Unit|Tenant|Due|Grace ends|Billed|Rent paid|Rent left|Fees left",
            rentroll,
            5,
            6,
            7,
            8,
        )
    )
    add(
        table(
            "arrears",
            "Current unpaid balances after grace. Days and age bands start the day after grace ends.",
            "Property|Unit|Tenant|Due|Days|Band|Rent|Fees|Total due",
            arrears,
            6,
            7,
            8,
        )
    )
    add(
        table(
            "fees",
            "By assessment date. Original includes waived and reversed fees. Open excludes both.",
            "Assessed|Property|Unit|Tenant|Status|Original|Waived|Paid|Open",
            penalties,
            5,
            6,
            7,
            8,
        )
    )
    if manager:
        expenses = []
        for e in (
            Expense.objects.filter(
                property__in=properties, status="PAID", incurred_on__range=(start, end)
            )
            .select_related("property")
            .order_by("incurred_on", "pk")
        ):
            portfolio[e.property_id]["cost"] += e.amount
            expenses.append([e.incurred_on, e.property.name, e.category, e.amount])
        add(
            table(
                "expenses",
                "Expense register entries currently marked paid, grouped by date incurred.",
                "Incurred|Property|Category|Amount",
                expenses,
                3,
            )
        )
        entries = (
            DepositEntry.objects.filter(tenancy__in=leases)
            .select_related("tenancy__unit__property", "tenancy__tenant")
            .order_by("created_at", "pk")
        )
        balances = defaultdict(lambda: [ZERO, ZERO, ZERO])
        movements = []
        for entry in entries:
            balances[entry.tenancy_id][
                {"RECEIPT": 0, "DEDUCTION": 1, "REFUND": 2}[entry.kind]
            ] += entry.amount
            if start <= day(entry.created_at) <= end:
                movements.append(
                    [
                        day(entry.created_at),
                        *identity(entry.tenancy),
                        entry.reference,
                        entry.get_kind_display(),
                        entry.amount if entry.kind == "RECEIPT" else -entry.amount,
                    ]
                )
        deposits = []
        for lease in leases.select_related("unit__property", "tenant").order_by("pk"):
            received, deducted, refunded = balances[lease.pk]
            held = received - deducted - refunded
            portfolio[lease.unit.property_id]["held"] += held
            if lease.deposit_amount or received:
                deposits.append(
                    [
                        *identity(lease),
                        lease.deposit_amount,
                        received,
                        deducted,
                        refunded,
                        held,
                    ]
                )
        add(
            table(
                "deposits",
                "Current deposit liability across all agreements, including ended agreements.",
                "Property|Unit|Tenant|Required|Received|Deducted|Refunded|Held",
                deposits,
                3,
                4,
                5,
                6,
                7,
            )
        )
        add(
            table(
                "movements",
                "By entry date. Refunds and deductions reduce the liability. Deposits do not count as rent.",
                "Date|Property|Unit|Tenant|Reference|Action|Change",
                movements,
                6,
            )
        )
        add(
            table(
                "portfolio",
                "Billed by due date. Rent paid against those bills includes advances. Receipts use payment dates. Arrears are current.",
                "Property|Billed|Rent paid|Rent left|Receipts|Arrears now",
                (
                    [
                        r["name"],
                        r["billed"],
                        r["covered"],
                        r["billed"] - r["covered"],
                        r["received"],
                        r["arrears"],
                    ]
                    for r in portfolio.values()
                ),
                1,
                2,
                3,
                4,
                5,
            )
        )
        add(
            table(
                "statement",
                "Current allocations of period receipts less paid expenses by incurred date. Net excludes credits and deposits and is before commission and payouts. See Landlord balances for available funds.",
                "Landlord|Property|Rent|Fees|Credit|Expenses|Net|Held now",
                (
                    [
                        r["owner"],
                        r["name"],
                        r["rent"],
                        r["fees"],
                        r["received"] - r["rent"] - r["fees"] - r["refunded"],
                        r["cost"],
                        r["rent"] + r["fees"] - r["cost"],
                        r["held"],
                    ]
                    for r in portfolio.values()
                ),
                2,
                3,
                4,
                5,
                6,
                7,
            )
        )
        if summary is None:
            owners = accounts(properties.select_related("landlord"))
            active = [b for b in owners.values() if b.terms]
            add(
                table(
                    "balances",
                    "Configured properties only. Opening plus monthly earnings less payouts and reservations. Check blocked accounts before use.",
                    "Landlord|Property|Opening|Net due|Paid out|Reserved|Available|Review",
                    (
                        [
                            b.site.landlord.full_name,
                            b.site.name,
                            b.opening,
                            b.balance - b.opening + b.paid,
                            b.paid,
                            b.reserved,
                            b.available,
                            b.blocked,
                        ]
                        for b in active
                    ),
                    2,
                    3,
                    4,
                    5,
                    6,
                )
            )
            add(
                table(
                    "commissions",
                    "Full activity months intersecting the filter. Commission uses verified rent. Direct receipts already held by the owner reduce net due.",
                    "Month|Landlord|Property|Rent|Penalties|Expenses|Rate %|Commission|Direct|Net due",
                    (
                        [
                            m.date,
                            b.site.landlord.full_name,
                            b.site.name,
                            m.rent,
                            m.penalties,
                            m.expenses,
                            m.rate,
                            m.commission,
                            m.direct,
                            m.net,
                        ]
                        for b in active
                        for m in sorted(b.months.values(), key=lambda m: m.date)
                        if start.replace(day=1) <= m.date <= end
                    ),
                    3,
                    4,
                    5,
                    7,
                    8,
                    9,
                )
            )
            payouts = (
                LandlordPayout.objects.filter(
                    property__in=properties,
                    status="PAID",
                    paid_at__date__range=(start, end),
                )
                .select_related(
                    "landlord", "property", "requested_by", "approved_by", "paid_by"
                )
                .order_by("paid_at", "pk")
            )
            add(
                table(
                    "payouts",
                    "Externally completed payments by recording date. Verify references against the bank or cash register.",
                    "Recorded|Landlord|Property|Requested by|Approved by|Recorded by|Reference|Amount",
                    (
                        [
                            day(p.paid_at),
                            p.landlord.full_name,
                            p.property.name,
                            p.requested_by.username,
                            p.approved_by.username,
                            p.paid_by.username,
                            p.reference,
                            p.amount,
                        ]
                        for p in payouts
                    ),
                    7,
                )
            )
    return result


@login_required
@require_GET
@never_cache
def reports(request):
    form = Filters(request)
    if not form.is_valid():
        return render(request, "core/reports.html", {"form": form}, status=400)
    d = form.cleaned_data
    books = build(form.properties(), d["start"], d["end"], is_manager(request.user))
    selection = books[d["report"]]
    scope = (
        " / ".join(str(d[k]) for k in ("landlord", "property") if d[k])
        or "All accessible properties"
    )
    dates = f"{d['start']:%d %b %Y} – {d['end']:%d %b %Y}"
    stamp = f"{timezone.localtime():%d %b %Y %H:%M %Z}"
    fmt = request.GET.get("export")
    if fmt:
        from .exports import download

        return download(fmt, books, selection, scope, dates, stamp)
    return render(
        request,
        "core/reports.html",
        dict(
            form=form,
            report=selection,
            current=selection.key in CURRENT,
            dates=dates,
            scope=scope,
            stamp=stamp,
            page=Paginator(selection.rows, 25).get_page(request.GET.get("page")),
        ),
    )
