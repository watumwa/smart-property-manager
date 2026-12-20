"""Role-scoped inbox backed by live work items and persistent tenant notices."""

from datetime import timedelta

from django.core.paginator import Paginator
from django.db.models import F, Q
from django.utils import timezone

from movein.models import VacateNotice
from movein.readiness import inspections_ready
from operations.models import LandlordPayout, MaintenanceRequest
from payments.models import CashHandover, CollectionAttempt, Payment
from tenants.models import Tenancy

from .access import is_manager, visible_properties


def sources(request, q=""):
    user = request.user
    if getattr(request, "portal", None):
        notes = user.rental_notices.order_by("-created_at", "-pk")
        return {
            "new": ("Unread", notes.filter(read_at=None), Q(message__icontains=q)),
            "read": ("Read", notes.filter(read_at__isnull=False), Q(message__icontains=q)),
        }
    collector = getattr(request, "collector", False)
    sites = visible_properties(user)
    today = timezone.localdate()
    entries = {}
    manager = is_manager(user)
    if manager or collector:
        from rent.accountability import scoped

        cases = scoped(user)
        search_case = Q(charge__tenancy__tenant__full_name__icontains=q) | Q(
            charge__tenancy__unit__unit_number__icontains=q
        )
        if manager:
            entries["disputes"] = ("Payment disputes", cases.filter(disputed=True), search_case)
            entries["escalations"] = (
                "Escalated rent", cases.filter(disputed=False, escalated=True), search_case
            )
            cases = cases.filter(escalated=False)
        else:
            cases = cases.filter(Q(outcome="") | Q(revisit__lte=today))
        entries["followup"] = ("Collection follow-up", cases.filter(disputed=False), search_case)
        cash = CashHandover.objects.select_related("collector").order_by("-created_at", "-pk")
        if collector:
            cash = cash.filter(collector=user)
        entries["cash"] = (
            "Handovers",
            cash.filter(received_at=None),
            Q(collector__username__icontains=q) | Q(note__icontains=q),
        )
        entries["variance"] = (
            "Cash differences",
            cash.filter(received_at__isnull=False, resolution__isnull=True).exclude(
                counted=F("expected")
            ),
            Q(collector__username__icontains=q),
        )
        payments = Payment.objects.filter(status="PENDING", tenancy__unit__property__in=sites)
        if collector:
            payments = payments.filter(method="CASH", recorded_by=user)
        entries["payments"] = (
            "Unverified",
            payments.select_related("tenancy__tenant", "tenancy__unit__property").order_by("-pk"),
            Q(tenancy__tenant__full_name__icontains=q)
            | Q(receipt_number__icontains=q)
            | Q(bank_reference__icontains=q),
        )
    if manager:
        entries["mobile"] = (
            "Mobile reviews",
            CollectionAttempt.objects.filter(status="REVIEW", tenancy__unit__property__in=sites)
            .select_related("tenancy__tenant", "tenancy__unit__property")
            .order_by("-pk"),
            Q(tenancy__tenant__full_name__icontains=q) | Q(reference__icontains=q),
        )
        entries["payouts"] = (
            "Payouts",
            LandlordPayout.objects.filter(status="PENDING", property__in=sites)
            .exclude(requested_by=user)
            .select_related("landlord", "property")
            .order_by("-pk"),
            Q(landlord__full_name__icontains=q) | Q(property__name__icontains=q),
        )
    if not collector:
        repairs = (
            MaintenanceRequest.objects.filter(property__in=sites, tenancy__isnull=False)
            .select_related("unit__property", "property")
            .order_by("-pk")
        )
        search = (
            Q(description__icontains=q)
            | Q(reported_by__icontains=q)
            | Q(property__name__icontains=q)
        )
        entries["repairs"] = (
            "Open requests",
            repairs.exclude(status__in=["COMPLETED", "CANCELLED"]),
            search,
        )
        if inspections_ready():
            entries["vacating"] = (
                "Move-outs",
                VacateNotice.objects.filter(
                    tenancy__status="ACTIVE", tenancy__unit__property__in=sites, withdrawn=False
                )
                .select_related("tenancy__tenant", "tenancy__unit__property")
                .order_by("intended_date", "pk"),
                Q(tenancy__tenant__full_name__icontains=q)
                | Q(tenancy__unit__property__name__icontains=q),
            )
        entries["expiry"] = (
            "Expiring soon",
            Tenancy.objects.filter(
                status="ACTIVE",
                unit__property__in=sites,
                end_date__range=(today, today + timedelta(days=30)),
            )
            .select_related("unit__property", "tenant")
            .order_by("end_date", "pk"),
            Q(tenant__full_name__icontains=q) | Q(unit__property__name__icontains=q),
        )
        entries["closed"] = (
            "Past requests",
            repairs.filter(status__in=["COMPLETED", "CANCELLED"]),
            search,
        )
    return entries


def counts(request):
    if not hasattr(request, "_alert_counts"):
        request._alert_counts = {
            key: qs.count()
            for key, (_, qs, _) in sources(request).items()
            if key not in ("read", "closed")
        }
    return request._alert_counts


def inbox_context(request):
    q = request.GET.get("q", "").strip()
    data = sources(request, q)
    totals = counts(request)
    tabs = [(key, title, totals.get(key)) for key, (title, _, _) in data.items()]
    current = request.GET.get("category", "")
    if current not in data:
        current = ""
    matches = []
    for key, (_, qs, search) in data.items():
        if current and key != current:
            continue
        if q:
            qs = qs.filter(search)
        matches.append((key, qs, qs.count() if q or key not in totals else totals[key]))
    # Page across categories without materialising all tenant and payment data.
    page = Paginator(range(sum(size for _, _, size in matches)), 20).get_page(
        request.GET.get("page")
    )
    offset = page.start_index() - 1
    rows = []
    for key, qs, size in matches:
        if offset >= size:
            offset -= size
            continue
        rows.extend((key, item) for item in qs[max(0, offset) : max(0, offset) + 20 - len(rows)])
        offset = 0
        if len(rows) == 20:
            break
    from acknowledgements.views import attach

    attach(request, rows)
    return dict(
        tabs=tabs, category=current, q=q, page=page, items=rows, manager=is_manager(request.user)
    )


def next_review(request, overdue_count):
    """Suggest one scoped queue. Leave every financial decision to the user."""
    totals = counts(request)
    for key, label, explanation in (
        ("disputes", "Payment disputes", "Investigate reported payments before collecting again."),
        ("escalations", "Escalated rent", "Check missed promises and unresolved balances."),
        ("followup", "Collection follow-up", "Confirm who is responsible for each overdue bill."),
        ("variance", "Cash differences", "Compare expected and counted cash before closing a handover."),
        ("mobile", "Mobile payments under review", "Check provider confirmation before requesting another payment."),
        ("cash", "Cash handovers", "Count the cash and compare it with the collector’s records."),
        ("payments", "Unverified payments", "Check pending receipts before following up on arrears."),
        ("payouts", "Payout requests", "Review the landlord balance and supporting records."),
        ("vacating", "Move-out notices", "Arrange inspections and check deposit balances."),
        ("repairs", "Maintenance requests", "Check the priority and assign the next repair."),
        ("expiry", "Expiring agreements", "Review renewals and planned move-outs."),
    ):
        if totals.get(key):
            return (totals[key], label, explanation, "/inbox/?category=" + key)
    if overdue_count:
        return (overdue_count, "Overdue bills", "Check rent balances and grace dates before contacting tenants.", "/arrears/")
    return None
