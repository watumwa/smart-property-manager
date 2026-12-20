from decimal import Decimal
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_POST
from core.access import is_manager, visible_properties
from .models import Payment, CashHandover, CashHandoverItem

class AmountForm(forms.Form):
    amount = forms.DecimalField(min_value=0, max_digits=14, decimal_places=2)
    note = forms.CharField(max_length=255, required=False)

def guard(request):
    if getattr(request, "portal", None) or not request.user.is_active:
        raise PermissionDenied
    if not is_manager(request.user) and not getattr(getattr(request.user, "staff_profile", None), "is_active", False):
        raise PermissionDenied

def available(user):
    return Payment.objects.filter(method="CASH", status__in=["PENDING", "VERIFIED"], recorded_by=user, handover_item__isnull=True, tenancy__unit__property__in=visible_properties(user))

@login_required
def centre(request):
    guard(request)
    receipts = available(request.user).select_related("tenancy__tenant", "tenancy__unit").order_by("created_at")
    history = CashHandover.objects.select_related("collector", "received_by").order_by("-pk")
    manager = is_manager(request.user)
    if not manager:
        history = history.filter(collector=request.user)
    handover = request.GET.get("handover", "")
    if handover.isdecimal() and len(handover) <= 18:
        history = history.filter(pk=int(handover))
    from django.core.paginator import Paginator
    from django.db.models import Sum, Count, Q
    from django.utils.dateparse import parse_date
    try:
        report_date = parse_date(request.GET.get("date", "")) or timezone.localdate()
    except ValueError:
        report_date = timezone.localdate()
    daily = Payment.objects.filter(method="CASH", created_at__date=report_date, tenancy__unit__property__in=visible_properties(request.user))
    if not manager:
        daily = daily.filter(recorded_by=request.user)
    performance = daily.values("recorded_by__username").annotate(
        receipts=Count("pk", filter=Q(status__in=["PENDING","VERIFIED"])),
        collected=Sum("amount", filter=Q(status__in=["PENDING","VERIFIED"])),
        verified=Sum("amount", filter=Q(status="VERIFIED")),
        pending=Sum("amount", filter=Q(status="PENDING")),
    ).order_by("recorded_by__username")
    template = "collector/handover.html" if getattr(request, "collector", False) else "rent/custody.html"
    return render(request, template, {"receipts": receipts, "expected": sum((p.amount for p in receipts), Decimal("0")), "history": Paginator(history, 25).get_page(request.GET.get("page")), "manager": manager, "performance": performance, "report_date": report_date})

@login_required
@require_POST
def submit(request):
    guard(request)
    form = AmountForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a valid declared amount and note.")
        return redirect("cash-custody")
    try:
        with transaction.atomic():
            ids = request.POST.getlist("receipt")
            if not ids or any(not x.isdecimal() for x in ids):
                raise ValueError("Select valid cash receipts.")
            receipts = list(available(request.user).filter(pk__in=ids).select_for_update(of=("self",)))
            if len(receipts) != len(set(ids)):
                raise ValueError("One or more receipts are no longer available.")
            expected = sum((p.amount for p in receipts), Decimal("0"))
            declared = form.cleaned_data["amount"]
            note = form.cleaned_data["note"].strip()
            if expected != declared and not note:
                raise ValueError("Explain the difference between expected and declared cash.")
            handover = CashHandover.objects.create(collector=request.user, expected=expected, declared=declared, note=note)
            CashHandoverItem.objects.bulk_create([CashHandoverItem(handover=handover, payment=p, amount=p.amount) for p in receipts])
    except (ValueError, IntegrityError) as exc:
        messages.error(request, str(exc) if isinstance(exc, ValueError) else "Receipts already submitted. Refresh and try again.")
    else:
        messages.success(request, "Cash handover submitted for independent confirmation.")
    return redirect("cash-custody")

@login_required
@require_POST
def receive(request, pk):
    guard(request)
    if not is_manager(request.user):
        raise PermissionDenied
    form = AmountForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a valid counted amount.")
        return redirect("cash-custody")
    with transaction.atomic():
        handover = get_object_or_404(CashHandover.objects.select_for_update(), pk=pk)
        if handover.collector_id == request.user.pk:
            raise PermissionDenied
        if handover.received_at:
            messages.warning(request, "Handover already confirmed.")
            return redirect("cash-custody")
        counted = form.cleaned_data["amount"]
        note = form.cleaned_data["note"].strip()
        if (counted != handover.expected or counted != handover.declared) and not note:
            messages.error(request, "Explain the cash discrepancy before confirming.")
            return redirect("cash-custody")
        handover.counted = counted
        handover.reconciliation_note = note
        handover.received_by = request.user
        handover.received_at = timezone.now()
        handover.save(update_fields=["counted", "reconciliation_note", "received_by", "received_at", "updated_at"])
    messages.success(request, "Cash count recorded. Tenant payment verification remains separate.")
    return redirect("cash-custody")


class ResolutionForm(forms.Form):
    outcome = forms.ChoiceField(choices=[("RECOVERED","Recovered"),("WRITE_OFF","Authorized write-off"),("EXCESS","Excess accounted for")])
    note = forms.CharField(max_length=255)

@login_required
@require_POST
def resolve(request, pk):
    from .models import CashDiscrepancyResolution
    guard(request)
    if not is_manager(request.user):
        raise PermissionDenied
    form = ResolutionForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Choose an outcome and provide a resolution explanation.")
        return redirect("cash-custody")
    with transaction.atomic():
        h = get_object_or_404(CashHandover.objects.select_for_update(), pk=pk, received_at__isnull=False)
        if request.user.pk in (h.collector_id, h.received_by_id):
            raise PermissionDenied
        if not h.discrepancy or CashDiscrepancyResolution.objects.filter(handover=h).exists():
            messages.error(request, "No unresolved discrepancy exists.")
            return redirect("cash-custody")
        outcome = form.cleaned_data["outcome"]
        if (h.discrepancy > 0) != (outcome == "EXCESS"):
            messages.error(request, "The resolution must match the discrepancy type.")
            return redirect("cash-custody")
        CashDiscrepancyResolution.objects.create(handover=h, outcome=outcome, note=form.cleaned_data["note"], resolved_by=request.user)
    messages.success(request, "Discrepancy resolution recorded. Original cash count and tenant payments remain unchanged.")
    return redirect("cash-custody")


class DepositForm(forms.Form):
    reference = forms.CharField(max_length=120)

@login_required
@require_POST
def deposit(request, pk):
    from .models import CashBankDeposit, BankTransaction
    guard(request)
    if not is_manager(request.user):
        raise PermissionDenied
    form = DepositForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter the bank deposit reference.")
        return redirect("cash-custody")
    try:
        with transaction.atomic():
            h = get_object_or_404(CashHandover.objects.select_for_update(), pk=pk, received_at__isnull=False)
            if h.counted is None or h.counted <= 0 or CashBankDeposit.objects.filter(handover=h).exists():
                raise ValueError("No undeposited positive cash count is available.")
            reference = form.cleaned_data["reference"]
            bank = BankTransaction.objects.select_for_update().filter(bank_reference=reference).first()
            if Payment.objects.filter(bank_reference=reference).exists() or (bank and (bank.matched_payment_id or bank.reconciliation_status != "UNMATCHED" or bank.amount != h.counted)):
                raise ValueError("Bank reference conflicts with an existing transaction.")
            CashBankDeposit.objects.create(handover=h, reference=reference, amount=h.counted, submitted_by=request.user)
    except (ValueError, IntegrityError):
        messages.error(request, "Deposit unavailable or reference already used.")
    else:
        messages.success(request, "Deposit recorded; awaiting independent bank reconciliation.")
    return redirect("cash-custody")

@login_required
@require_POST
def reconcile_deposit(request, pk):
    from .models import CashBankDeposit, BankTransaction
    guard(request)
    if not is_manager(request.user):
        raise PermissionDenied
    with transaction.atomic():
        d = get_object_or_404(CashBankDeposit.objects.select_for_update(), pk=pk)
        if d.submitted_by_id == request.user.pk:
            raise PermissionDenied
        if d.verified_at:
            messages.error(request, "Deposit already reconciled.")
            return redirect("cash-custody")
        bank = BankTransaction.objects.select_for_update().filter(bank_reference=d.reference, amount=d.amount, matched_payment__isnull=True, reconciliation_status="UNMATCHED").first()
        if not bank:
            messages.error(request, "Import an unmatched bank transaction with the exact reference and amount first.")
            return redirect("cash-custody")
        d.bank_transaction = bank
        d.verified_by = request.user
        d.verified_at = timezone.now()
        d.save(update_fields=["bank_transaction","verified_by","verified_at","updated_at"])
        bank.reconciliation_status = "RECONCILED"
        bank.save(update_fields=["reconciliation_status","updated_at"])
    messages.success(request, "Bank deposit reconciled without creating another tenant payment.")
    return redirect("cash-custody")


@login_required
def workspace(request):
    from uuid import uuid4
    from django.db.models import Sum
    from .forms import CashPaymentForm
    guard(request)
    own = Payment.objects.filter(recorded_by=request.user, method="CASH", tenancy__unit__property__in=visible_properties(request.user))
    today = own.filter(created_at__date=timezone.localdate(), status__in=["PENDING","VERIFIED"])
    from django.core.paginator import Paginator
    from django.db.models import Q
    q = request.GET.get("q", "").strip()
    state = request.GET.get("state", "")
    recent = own.select_related("tenancy__tenant", "tenancy__unit").order_by("-pk")
    if q:
        recent = recent.filter(Q(tenancy__tenant__full_name__icontains=q) |
                               Q(receipt_number__icontains=q) | Q(tenancy__unit__unit_number__icontains=q))
    if state in dict(Payment.STATUS):
        recent = recent.filter(status=state)
    template = "collector/workspace.html" if getattr(request, "collector", False) else "rent/collector.html"
    return render(request, template, {
        "cash_form": CashPaymentForm(properties=visible_properties(request.user)),
        "submission": uuid4(),
        "today_total": today.aggregate(total=Sum("amount"))["total"] or Decimal("0"),
        "today_count": today.count(),
        "unsubmitted": available(request.user).aggregate(total=Sum("amount"))["total"] or Decimal("0"),
        "recent": Paginator(recent, 20).get_page(request.GET.get("page")),
        "q": q, "state": state, "states": Payment.STATUS,
    })
