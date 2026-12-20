from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.access import is_manager
from payments.models import Payment, PaymentAllocation
from tenants.notices import notify
from .models import CollectionCase, RentCharge

OUTCOMES = {
    "unpaid": "Not paid",
    "promise": "Promised to pay",
    "visit": "Tenant unavailable",
    "dispute": "Disputed payment",
}


def collectors(site):
    return User.objects.filter(
        is_active=True, is_superuser=False, staff_profile__is_active=True,
        staff_profile__role="COLLECTOR", property_assignments__property_id=site,
        rental_account__isnull=True,
    ).order_by("username")


def balances(qs, ref):
    paid = PaymentAllocation.objects.filter(rent_charge_id=OuterRef(ref)).values(
        "rent_charge_id"
    ).annotate(total=Sum("allocated_amount")).values("total")
    return qs.annotate(credited=Coalesce(paid, Decimal("0.00")))


def open_cases():
    waiting = Payment.objects.filter(tenancy_id=OuterRef("charge__tenancy_id"), status="PENDING")
    return balances(CollectionCase.objects.filter(closed=False), "charge_id").annotate(
        remaining=F("charge__amount") - F("credited"), pending=Exists(waiting)
    ).filter(Q(remaining__gt=0) | Q(disputed=True)).select_related(
        "charge__tenancy__unit__property", "charge__tenancy__tenant", "collector"
    )


def scoped(user):
    qs = open_cases()
    if is_manager(user):
        return qs
    return qs.filter(collector=user, charge__tenancy__unit__property__assignments__staff=user)


@transaction.atomic
def sync_bill(pk, today):
    bill = RentCharge.objects.select_for_update().select_related("tenancy__unit").get(pk=pk)
    case = CollectionCase.objects.select_for_update().filter(charge=bill).first()
    if today <= bill.grace_deadline or not bill.balance or bill.tenancy.status != "ACTIVE":
        if case and not case.closed and not case.disputed:
            case.closed = True
            case.save()
            case.events.create(action="Follow-up closed", note="No active overdue principal")
        return
    eligible = list(collectors(bill.tenancy.unit.property_id).values_list("pk", flat=True))
    if not case:
        case = CollectionCase.objects.create(charge=bill, deadline=bill.grace_deadline)
        case.events.create(action="Grace period expired", amount=bill.balance)
    if case.revisit and case.revisit <= today and case.outcome in ("promise", "visit"):
        case.events.create(action="Follow-up due", note=f"Previous commitment: {case.revisit}")
        case.outcome = ""
        case.save()
    before = (case.closed, case.collector_id, case.escalated, case.deadline)
    if case.closed:
        case.closed = False
        case.revisit = None
        case.outcome = ""
        case.events.create(action="Balance reopened", amount=bill.balance)
    case.deadline = bill.grace_deadline
    if case.collector_id not in eligible:
        new = eligible[0] if len(eligible) == 1 else None
        if new != case.collector_id:
            case.collector_id = new
            case.events.create(action="Assignment changed", note=str(case.collector or "Unassigned"))
            case.outcome = ""
            case.revisit = None
    if (case.disputed or today > case.deadline + timedelta(days=1)
            or (case.revisit and today >= case.revisit)) and not case.escalated:
        case.escalated = True
        case.events.create(action="Escalated for management review")
    if before != (case.closed, case.collector_id, case.escalated, case.deadline):
        case.save()


def refresh(today=None):
    today = today or timezone.localdate()
    bills = balances(RentCharge.objects.filter(due_date__lt=today, tenancy__status="ACTIVE"), "pk")
    ids = bills.filter(amount__gt=F("credited")).values_list("pk", flat=True)
    active = CollectionCase.objects.filter(closed=False).values_list("charge_id", flat=True)
    for pk in sorted(set(ids).union(active)):
        sync_bill(pk, today)


class Report(forms.Form):
    amount = forms.DecimalField(min_value=1, max_digits=14, decimal_places=2)
    paid_on = forms.DateField()
    note = forms.CharField(max_length=500)


@transaction.atomic
def update(request, manager, portal, today):
    data = request.POST
    user = request.user
    case = get_object_or_404(CollectionCase.objects.select_for_update(), pk=data.get("case"), closed=False)
    bill = case.charge
    lease = bill.tenancy
    if portal:
        if portal.tenancy_id != lease.pk:
            raise PermissionDenied
    elif not scoped(user).filter(pk=case.pk).exists():
        raise PermissionDenied
    if data.get("version") != case.updated_at.isoformat():
        return HttpResponseBadRequest("This case has changed. Reload before submitting.")
    action = data.get("action")
    note = data.get("note", "").strip()
    extra = {}
    if (not bill.balance or lease.status != "ACTIVE") and not (manager and action == "resolve"):
        return HttpResponseBadRequest("The rent has already been covered.")
    if portal:
        form = Report(data)
        if action != "report" or case.disputed or not form.is_valid():
            return HttpResponseBadRequest("Check the amount, payment date and details or contact management.")
        extra = form.cleaned_data
        note = extra.pop("note")
        if not lease.start_date <= extra["paid_on"] <= today:
            return HttpResponseBadRequest("Check the payment date or contact management for advance payments.")
        case.disputed = case.escalated = True
        label = "Tenant reported payment"
    elif manager and action == "assign":
        owner = get_object_or_404(collectors(lease.unit.property_id), pk=data.get("collector"))
        if case.collector_id == owner.pk:
            return redirect("accountability")
        case.collector = owner
        case.outcome = ""
        case.revisit = None
        label, note = "Assigned collector", owner.username
    elif manager and action == "resolve" and case.disputed:
        if not note or len(note) > 500:
            return HttpResponseBadRequest("Record the investigation result and reference.")
        case.disputed = False
        case.closed = not bill.balance or lease.status != "ACTIVE"
        case.outcome = ""
        label = "Management reviewed dispute"
    elif not manager and action in OUTCOMES and not case.disputed:
        if not note or len(note) > 500:
            return HttpResponseBadRequest("A short explanation is required.")
        case.revisit = None
        if action in ("promise", "visit"):
            try:
                day = forms.DateField().clean(data.get("revisit"))
            except forms.ValidationError:
                day = None
            if not day or day <= today:
                return HttpResponseBadRequest("Choose a future follow-up date.")
            case.revisit = day
            note += f" — Follow up {day}"
        case.outcome = action
        if action == "dispute":
            case.disputed = case.escalated = True
        label = OUTCOMES[action]
    else:
        raise PermissionDenied
    case.save()
    event = case.events.create(actor=user, action=label, note=note, **extra)
    if action in ("report", "resolve", "dispute"):
        notify(lease.pk, f"case-{event.pk}", f"Rent due {bill.due_date}. {label}. Check your statement or contact management. Only verified payments change your balance.")
    messages.success(request, "Follow-up saved. No payment or penalty was posted.")
    return redirect("accountability")


def valid_pk(value):
    return value.isascii() and value.isdigit() and len(value) <= 18


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def centre(request):
    user = request.user
    portal = getattr(request, "portal", None)
    manager = not portal and is_manager(user)
    today = timezone.localdate()
    if not (portal or manager or getattr(request, "collector", False)):
        raise PermissionDenied
    if request.method == "POST":
        keys = ("case", "collector") if request.POST.get("action") == "assign" else ("case",)
        if not all(valid_pk(request.POST.get(k, "")) for k in keys):
            return HttpResponseBadRequest("Invalid record.")
        return update(request, manager, portal, today)
    qs = open_cases().filter(charge__tenancy_id=portal.tenancy_id) if portal else scoped(user)
    summary = []
    if manager:
        summary = qs.values("collector__username").annotate(
            expected=Sum("charge__amount"), recorded=Sum("credited"), outstanding=Sum("remaining")
        ).order_by("collector__username")
    target = request.GET.get("case", "")
    if valid_pk(target):
        qs = qs.filter(pk=target)
    mode = request.GET.get("show")
    if mode == "urgent":
        qs = qs.filter(Q(escalated=True) | Q(disputed=True))
    elif mode == "missing":
        qs = qs.filter(outcome="", disputed=False)
    elif mode == "due":
        qs = qs.filter(revisit__lte=today)
    page = Paginator(qs.order_by("-disputed", "-escalated", "deadline", "pk"), 20).get_page(request.GET.get("page"))
    for case in page:
        case.label = OUTCOMES.get(case.outcome)
        case.lease = case.charge.tenancy
        case.overdue = case.revisit and case.revisit <= today
        if manager:
            case.options = collectors(case.lease.unit.property_id)
        if not portal:
            events = case.events.select_related("actor")
            case.history = events if manager else events.filter(actor=user)
    return render(request, "rent/accountability.html", dict(
        page=page, summary=summary, manager=manager, outcomes=OUTCOMES,
        tomorrow=today+timedelta(days=1), today=today,
    ))
