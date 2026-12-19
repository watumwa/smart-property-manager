"""Owner balances from current allocations, effective terms and recorded remittances."""

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from payments.models import PaymentAllocation
from properties.models import Property
from rent.models import ManagementFee

from .models import CommissionTerm, Expense, LandlordPayout

ZERO = Decimal("0")


@dataclass
class Month:
    date: date
    rent: Decimal = ZERO
    penalties: Decimal = ZERO
    expenses: Decimal = ZERO
    rate: Decimal = ZERO
    direct: Decimal = ZERO
    direct_methods: tuple = ()

    @property
    def commission(self):
        return (self.rent * self.rate / 100).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )

    @property
    def net(self):
        return (
            self.rent + self.penalties - self.expenses - self.commission - self.direct
        )


@dataclass
class Account:
    site: Property
    terms: list = field(default_factory=list)
    months: dict = field(default_factory=dict)
    paid: Decimal = ZERO
    reserved: Decimal = ZERO
    blocked: str = ""

    @property
    def opening(self):
        return self.terms[0].opening_balance if self.terms else ZERO

    @property
    def balance(self):
        return (
            self.opening + sum((m.net for m in self.months.values()), ZERO) - self.paid
        )

    @property
    def available(self):
        return self.balance - self.reserved

    def month(self, date):
        if date not in self.months:
            term = next(
                (t for t in reversed(self.terms) if t.effective_month <= date), None
            )
            if not term:
                return None
            self.months[date] = Month(
                date, rate=term.percent, direct_methods=tuple(term.direct_methods)
            )
        return self.months[date]

    def total(self, field):
        return sum((getattr(m, field) for m in self.months.values()), ZERO)

    def snapshot(self):
        values = {
            name: self.total(name)
            for name in ("rent", "penalties", "commission", "expenses", "direct")
        }
        values.update(opening=self.opening, paid=self.paid, balance=self.balance)
        return {key: str(value) for key, value in values.items()}


def accounts(sites, today=None):
    today = today or timezone.localdate()
    books = {site.pk: Account(site) for site in sites}
    if not books:
        return books
    for term in CommissionTerm.objects.filter(property_id__in=books):
        account = books[term.property_id]
        account.terms.append(term)
        if term.landlord_id != account.site.landlord_id:
            account.blocked = "Ownership changed. Reconcile the account before paying."
    active = [b for b in books.values() if b.terms]
    if not active:
        return books
    start = min(b.terms[0].effective_month for b in active)
    for b in active:
        b.month(today.replace(day=1))
    for site_id, month in (
        ManagementFee.objects.filter(property_id__in=books, billing_month__gte=start)
        .exclude(status="WAIVED")
        .values_list("property_id", "billing_month")
    ):
        b = books[site_id]
        if b.terms and month >= b.terms[0].effective_month:
            b.blocked = (
                "Existing management fees overlap this period. Reconcile before paying."
            )
    allocations = PaymentAllocation.objects.filter(
        payment__status="VERIFIED",
        payment__tenancy__unit__property_id__in=books,
        payment__payment_date__date__range=(start, today),
    )
    for row in (
        allocations.annotate(period=TruncMonth("payment__payment_date"))
        .values("payment__tenancy__unit__property_id", "period", "payment__method")
        .annotate(
            rent=Sum("allocated_amount", filter=Q(rent_charge__isnull=False)),
            penalties=Sum("allocated_amount", filter=Q(late_fee__isnull=False)),
        )
        .order_by()
    ):
        month = books[row["payment__tenancy__unit__property_id"]].month(
            row["period"].date()
        )
        if month:
            month.rent += row["rent"] or ZERO
            month.penalties += row["penalties"] or ZERO
            if row["payment__method"] in month.direct_methods:
                month.direct += (row["rent"] or ZERO) + (row["penalties"] or ZERO)
    costs = Expense.objects.filter(
        property_id__in=books, status="PAID", incurred_on__range=(start, today)
    )
    for row in (
        costs.annotate(period=TruncMonth("incurred_on"))
        .values("property_id", "period")
        .annotate(amount=Sum("amount"))
        .order_by()
    ):
        month = books[row["property_id"]].month(row["period"])
        if month:
            month.expenses = row["amount"]
    for row in (
        LandlordPayout.objects.filter(
            property_id__in=books, status__in=["PENDING", "APPROVED", "PAID"]
        )
        .values("property_id", "status")
        .annotate(amount=Sum("amount"))
        .order_by()
    ):
        b = books[row["property_id"]]
        if row["status"] == "PAID":
            b.paid += row["amount"]
        else:
            b.reserved += row["amount"]
    return books
