import uuid

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.access import is_manager, visible_properties
from payments.models import Payment
from rent.models import ManagementFee
from tenants.models import Tenancy
from tenants.workflow import audit

from .accounts import accounts
from .models import CommissionTerm, LandlordPayout


class Terms(forms.Form):
    effective_month = forms.DateField(
        input_formats=["%Y-%m"],
        widget=forms.DateInput(format="%Y-%m", attrs={"type": "month"}),
    )
    percent = forms.DecimalField(
        label="Commission on rent (%)",
        max_digits=5,
        decimal_places=2,
        min_value=0,
        max_value=100,
    )
    opening_balance = forms.DecimalField(
        label="Opening balance (UGX)",
        max_digits=16,
        decimal_places=0,
        help_text="Enter 0 if settled. A negative amount is owed by the landlord.",
    )
    direct_methods = forms.MultipleChoiceField(
        required=False,
        choices=Payment.METHOD,
        initial=["BANK_TRANSFER", "MANUAL_BANK"],
        label="Paid directly to the landlord",
        widget=forms.CheckboxSelectMultiple,
        help_text="Tick every method received by the landlord. Unticked methods are held by management. Confirm who receives each method before saving.",
    )
    agreement = forms.CharField(max_length=180, label="Agreement or approval reference")
    confirmed = forms.BooleanField(
        label="I checked the rates, previous payments and opening balance against the agreement."
    )

    def __init__(self, *args, existing, **kwargs):
        super().__init__(*args, **kwargs)
        if existing:
            self.fields["direct_methods"].initial = existing.direct_methods
            self.fields.pop("opening_balance")
            self.fields[
                "confirmed"
            ].label = "I checked this future rate against the agreement."


class Request(forms.Form):
    submission = forms.UUIDField(widget=forms.HiddenInput)
    amount = forms.DecimalField(
        label="Payout amount (UGX)", min_value=1, max_digits=16, decimal_places=0
    )


def set_terms(user, site, data):
    last = site.commission_terms.last()
    month = data["effective_month"]
    current = timezone.localdate().replace(day=1)
    if last and month <= max(last.effective_month, current):
        raise ValidationError("Choose a future month after the latest scheduled rate.")
    if not last and month > current:
        raise ValidationError("Start the account this month or earlier.")
    if (
        ManagementFee.objects.filter(property=site, billing_month__gte=month)
        .exclude(status="WAIVED")
        .exists()
    ):
        raise ValidationError(
            "Existing management fees overlap. Reconcile them and start after the last recorded month."
        )
    term = CommissionTerm.objects.create(
        property=site,
        landlord=site.landlord,
        created_by=user,
        effective_month=month,
        percent=data["percent"],
        agreement=data["agreement"],
        direct_methods=data["direct_methods"],
        opening_balance=data.get("opening_balance", 0),
    )
    audit(
        user,
        term,
        "COMMISSION_TERMS",
        site=site.pk,
        month=str(month),
        rate=str(term.percent),
        opening=str(term.opening_balance),
        direct=term.direct_methods,
    )


def change(user, site, action, post, data):
    # All payout decisions for one property share the property lock. Allocation
    # changes take a tenancy lock, so wait for those before reading the ledger.
    if action == "terms":
        return set_terms(user, site, data)
    if action not in {"request", "approve", "cancel", "reject", "pay"}:
        raise PermissionDenied
    if action != "request":
        key = post.get("payout", "")
        if not key.isdecimal() or len(key) > 18:
            raise PermissionDenied
        row = get_object_or_404(
            LandlordPayout.objects.select_for_update(), property=site, pk=key
        )
        if row.status not in ("PENDING", "APPROVED"):
            raise ValidationError("This payout is already closed.")
        if action in ("cancel", "reject"):
            if action == "reject" and (
                row.status != "PENDING" or user == row.requested_by
            ):
                raise PermissionDenied
            if action == "cancel" and user != row.requested_by:
                raise PermissionDenied
            row.reason = post.get("reason", "").strip()
            if not 1 <= len(row.reason) <= 200:
                raise ValidationError("Enter the reason for closing this request.")
            row.status = "CANCELLED" if action == "cancel" else "REJECTED"
            row.save()
            audit(user, row, row.status, row.reason)
            return
    list(
        Tenancy.objects.select_for_update()
        .filter(unit__property=site)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    book = accounts([site])[site.pk]
    if not book.terms or book.blocked:
        raise ValidationError(book.blocked or "Set up the commission agreement first.")
    if action == "request":
        if book.reserved or data["amount"] > book.available:
            raise ValidationError("Check the available balance and any open payout.")
        row = LandlordPayout.objects.create(
            property=site,
            landlord=site.landlord,
            requested_by=user,
            snapshot=book.snapshot(),
            **data,
        )
    else:
        if row.landlord_id != site.landlord_id or book.available < 0:
            raise ValidationError(
                "Ownership or funds have changed. Reconcile before proceeding."
            )
        if action == "approve":
            if row.status != "PENDING" or row.requested_by == user:
                raise PermissionDenied
            row.status = "APPROVED"
            row.approved_by = user
            row.approved_at = timezone.now()
        elif action == "pay":
            if (
                row.status != "APPROVED"
                or not row.approved_by_id
                or row.approved_by_id == row.requested_by_id
            ):
                raise PermissionDenied
            ref = post.get("reference", "").strip().upper()
            if not 1 <= len(ref) <= 100:
                raise ValidationError("Enter the external payment reference.")
            row.status = "PAID"
            row.reference = ref
            row.paid_at = timezone.now()
            row.paid_by = user
        row.save()
    audit(
        user,
        row,
        "PAYOUT_" + row.status,
        site=site.pk,
        amount=str(row.amount),
        reference=row.reference,
        balances=book.snapshot(),
    )


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def owners(request, pk=None):
    if not is_manager(request.user):
        raise PermissionDenied
    sites = (
        visible_properties(request.user)
        .select_related("landlord")
        .order_by("landlord__full_name", "name", "pk")
    )
    if pk is None:
        if request.method != "GET":
            raise PermissionDenied
        from django.db.models import Q
        q = request.GET.get("q","").strip()
        if q:
            sites = sites.filter(Q(name__icontains=q) | Q(landlord__full_name__icontains=q))
        page = Paginator(sites, 20).get_page(request.GET.get("page"))
        return render(request, "operations/owners.html",
                      dict(accounts=accounts(page.object_list).values(), page=page, q=q))
    site = get_object_or_404(sites, pk=pk)
    action = request.POST.get("action")
    forms_by_action = {
        "terms": Terms(
            request.POST if action == "terms" else None,
            existing=site.commission_terms.last(),
        ),
        "request": Request(
            request.POST if action == "request" else None,
            initial={"submission": uuid.uuid4()},
        ),
    }
    if request.method == "POST":
        form = forms_by_action.get(action)
        if form is None or form.is_valid():
            try:
                with transaction.atomic():
                    locked = get_object_or_404(
                        visible_properties(request.user).select_for_update(), pk=site.pk
                    )
                    if str(locked.landlord_id) != request.POST.get("owner"):
                        raise ValidationError(
                            "Owner details changed. Reload this account."
                        )
                    if action == "terms":
                        previous = locked.commission_terms.last()
                        expected = str(previous.pk) if previous else ""
                        if request.POST.get("prior", "") != expected or bool(
                            previous
                        ) == ("opening_balance" in form.fields):
                            raise ValidationError("Terms changed. Reload the account.")
                    change(
                        request.user,
                        locked,
                        action,
                        request.POST,
                        form.cleaned_data if form else {},
                    )
            except IntegrityError:
                messages.error(
                    request,
                    "Duplicate request or reference. Check the history before trying again.",
                )
            except ValidationError as err:
                messages.error(request, err.messages[0])
            else:
                messages.success(
                    request,
                    {
                        "terms": "Commission agreement saved.",
                        "request": "Payout reserved for approval.",
                        "approve": "Approved. Record the reference after paying externally.",
                        "pay": "Payment recorded.",
                        "cancel": "Request cancelled.",
                        "reject": "Request rejected.",
                    }[action],
                )
            return redirect("owner-account", pk=site.pk)
    book = accounts([site])[site.pk]
    history = site.payouts.select_related("requested_by", "approved_by", "paid_by")
    return render(
        request,
        "operations/account.html",
        dict(
            book=book,
            site=site,
            months=sorted(book.months.values(), key=lambda m: m.date, reverse=True),
            prior=book.terms[-1].pk if book.terms else "",
            terms=forms_by_action["terms"],
            payout=forms_by_action["request"],
            pending=history.filter(status__in=["PENDING", "APPROVED"]).first(),
            page=Paginator(history, 20).get_page(request.GET.get("page")),
        ),
    )
