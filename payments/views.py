from decimal import Decimal
from uuid import UUID, uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from core.access import is_manager, visible_properties
from movein.services import PAYABLE
from tenants.models import Tenancy

from .forms import CashPaymentForm, StatementUploadForm, TransactionMatchForm
from .models import BankTransaction, CashSubmission, Payment
from .services import (
    import_equity_statement,
    match_transaction,
    record_cash_payment,
    verify_and_allocate,
)


@login_required
def payment_list(request, cash_form=None):
    allowed_properties = visible_properties(request.user)
    payments = (
        Payment.objects.select_related(
            "tenancy__tenant",
            "tenancy__unit__property",
            "bank_transaction",
        )
        .filter(tenancy__unit__property__in=allowed_properties)
        .order_by("-created_at")
    )
    verified_total = payments.filter(status="VERIFIED").aggregate(total=Sum("amount"))[
        "total"
    ] or Decimal("0.00")

    can_manage = is_manager(request.user)
    unmatched_transactions = BankTransaction.objects.none()
    matchable_tenancies = Tenancy.objects.none()
    if can_manage:
        unmatched_transactions = BankTransaction.objects.filter(
            reconciliation_status="UNMATCHED",
            matched_payment__isnull=True,
        ).order_by("transaction_date", "id")
        matchable_tenancies = (
            Tenancy.objects.filter(
                PAYABLE,
                payment_reference__isnull=False,
                unit__property__in=allowed_properties,
            )
            .select_related("tenant", "unit__property")
            .order_by("unit__property__name", "unit__unit_number")
        )

    from django.core.paginator import Paginator
    from django.db.models import Q

    q = request.GET.get("q", "").strip()
    state = request.GET.get("state", "")
    records = payments
    if q:
        records = records.filter(
            Q(receipt_number__icontains=q)
            | Q(bank_reference__icontains=q)
            | Q(tenancy__tenant__full_name__icontains=q)
            | Q(tenancy__unit__unit_number__icontains=q)
            | Q(tenancy__payment_reference__icontains=q)
        )
    if state in dict(Payment.STATUS):
        records = records.filter(status=state)
    return render(
        request,
        "rent/payments.html",
        {
            "payments": Paginator(records, 25).get_page(request.GET.get("page")),
            "q": q,
            "state": state,
            "states": Payment.STATUS,
            "verified_total": verified_total,
            "pending_count": payments.filter(status="PENDING").count(),
            "unmatched_transactions": unmatched_transactions,
            "unmatched_count": unmatched_transactions.count(),
            "matchable_tenancies": matchable_tenancies,
            "statement_form": StatementUploadForm(),
            "submission": uuid4(),
            "cash_form": cash_form
            if cash_form is not None
            else CashPaymentForm(
                properties=allowed_properties,
                initial={"tenancy": request.GET.get("lease")},
            ),
            "can_manage": can_manage,
        },
    )


@login_required
@require_POST
def record_cash(request):
    allowed_properties = visible_properties(request.user)
    collector = getattr(request, "collector", False)
    destination = "collector-workspace" if collector else "payment-list"
    form = CashPaymentForm(request.POST, properties=allowed_properties)
    if not form.is_valid():
        if not collector and request.POST.get("submission") and "tenancy" not in form.errors:
            messages.error(request, "Check the highlighted cash receipt fields.")
            return payment_list(request, cash_form=form)
        messages.error(
            request,
            " ".join(error for errors in form.errors.values() for error in errors),
        )
        return redirect(destination)

    try:
        key = UUID(request.POST.get("submission", ""))
        with transaction.atomic():
            payment = record_cash_payment(
                tenancy=form.cleaned_data["tenancy"],
                amount=form.cleaned_data["amount"],
                payment_date=form.cleaned_data["payment_date"],
                payer_name=form.cleaned_data["payer_name"],
                source_note=form.cleaned_data["source_note"],
                user=request.user,
            )
            CashSubmission.objects.create(key=key, payment=payment)
    except IntegrityError:
        messages.warning(
            request,
            "Receipt already submitted or conflicting. Review Payments before trying again.",
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Cash receipt {payment.receipt_number} recorded and awaiting verification.",
        )
    return redirect(destination)


@login_required
@require_POST
def import_statement(request):
    if not is_manager(request.user):
        messages.error(request, "Only a manager can import bank statements.")
        return redirect("payment-list")

    form = StatementUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(
            request,
            " ".join(error for errors in form.errors.values() for error in errors),
        )
        return redirect("payment-list")

    try:
        result = import_equity_statement(
            form.cleaned_data["statement_file"],
            user=request.user,
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            (
                f"Statement processed: {result['created']} new, "
                f"{result['auto_matched']} automatically matched, "
                f"{result['duplicates']} duplicate."
            ),
        )
    return redirect("payment-list")


@login_required
@require_POST
def match_bank_transaction(request, pk):
    if not is_manager(request.user):
        messages.error(request, "Only a manager can match bank transactions.")
        return redirect("payment-list")

    bank_transaction = get_object_or_404(
        BankTransaction,
        pk=pk,
        reconciliation_status="UNMATCHED",
        matched_payment__isnull=True,
    )
    form = TransactionMatchForm(
        request.POST,
        properties=visible_properties(request.user),
    )
    if not form.is_valid():
        messages.error(request, "Select a confirmed tenancy.")
        return redirect("payment-list")

    try:
        payment = match_transaction(
            bank_transaction,
            form.cleaned_data["tenancy"],
            user=request.user,
        )
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Transaction matched to {payment.tenancy}. Verify it to post the rent.",
        )
    return redirect("payment-list")


@login_required
@require_POST
def verify_payment(request, pk):
    payment = get_object_or_404(
        Payment,
        pk=pk,
        tenancy__unit__property__in=visible_properties(request.user),
    )
    if not is_manager(request.user):
        messages.error(request, "Only a manager can verify payments.")
        return redirect("payment-list")
    if payment.method == "CASH" and payment.recorded_by_id == request.user.pk:
        messages.error(request, "A different manager must verify this cash receipt.")
        return redirect("payment-list")
    try:
        verify_and_allocate(payment, request.user)
        messages.success(request, "Payment verified and allocated.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("payment-list")


@login_required
def payment_receipt(request, pk):
    payment = get_object_or_404(
        Payment.objects.select_related(
            "tenancy__tenant",
            "tenancy__unit__property",
            "verified_by",
            "recorded_by",
            "bank_transaction",
        ).prefetch_related(
            "allocations__rent_charge",
            "allocations__late_fee",
        ),
        pk=pk,
        status="VERIFIED",
        **(
            {"tenancy_id": request.portal.tenancy_id}
            if request.portal
            else {"tenancy__unit__property__in": visible_properties(request.user)}
        ),
    )
    if getattr(request, "collector", False) and (payment.recorded_by_id != request.user.pk or payment.method != "CASH"):
        from django.http import Http404
        raise Http404
    from core.providers import uganda
    from urllib.parse import urlencode
    from .receipt_delivery import receipt_text
    phone = uganda(payment.tenancy.tenant.phone)
    account = getattr(payment.tenancy, "portal", None)
    consent = bool(phone and account and account.user.is_active and account.sms_phone == phone)
    share = ""
    if phone and not request.portal:
        share = "https://wa.me/" + phone.lstrip("+") + "?" + urlencode({"text":receipt_text(payment)})
    from movein.services import coverage
    return render(request, "rent/payment_receipt.html", {"advance": coverage(payment.tenancy), "payment": payment, "whatsapp_url":share, "can_send_sms":consent and is_manager(request.user) and not request.portal})

@login_required
@require_POST
def queue_receipt_sms(request, pk):
    from core.providers import uganda
    from tenants.tasks import enabled
    from .models import ReceiptSMS
    from django.core.exceptions import PermissionDenied
    if request.portal or not is_manager(request.user):
        raise PermissionDenied
    p = get_object_or_404(Payment, pk=pk, status="VERIFIED")
    phone = uganda(p.tenancy.tenant.phone)
    account = getattr(p.tenancy,"portal",None)
    if not enabled() or not phone or not account or not account.user.is_active or account.sms_phone != phone:
        messages.error(request,"SMS unavailable: check provider configuration and tenant SMS consent.")
    else:
        item, created = ReceiptSMS.objects.get_or_create(payment=p, defaults={"phone":phone})
        messages.info(request,"Receipt queued for SMS delivery." if created else f"SMS already recorded: {item.status}.")
    return redirect("payment-receipt",pk=pk)
