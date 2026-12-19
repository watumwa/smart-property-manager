from django import forms
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm, UserCreationForm
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import is_manager, visible_properties
from core.providers import uganda
from operations.models import LandlordPayout, MaintenanceRequest
from operations.views import change_repair
from payments.mobile import MobileForm, available, reconcile, start
from payments.models import CollectionAttempt, Payment

from .models import PortalAccount, Tenancy
from .notices import upcoming
from .tasks import enabled
from .workflow import audit, held


class PortalBoundary:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        request.portal = None
        if not request.user.is_authenticated:
            return
        account = getattr(request.user, "rental_account", None)
        if not account:
            return
        request.portal = account
        name = request.resolver_match.view_name
        if name == "logout" or name.startswith("pwa-"):
            return
        if account.must_change and name != "portal-password":
            return redirect("portal-password")
        if name in ("dashboard", "login"):
            return redirect("portal")
        if name not in {
            "portal",
            "portal-password",
            "tenant-file",
            "payment-receipt",
            "inbox",
            "tenancy-statement",
            "mobile-start",
            "portal-sms",
        }:
            raise PermissionDenied


def badge(request):
    if not request.user.is_authenticated:
        return {}
    if getattr(request, "portal", None):
        return {"unread": request.user.rental_notices.filter(read_at=None).count()}
    count = MaintenanceRequest.objects.filter(
        property__in=visible_properties(request.user),
        status="OPEN",
        tenancy__isnull=False,
    ).count()
    if is_manager(request.user):
        count += (
            Payment.objects.filter(status="PENDING").count()
            + CollectionAttempt.objects.filter(status="REVIEW").count()
            + LandlordPayout.objects.filter(status="PENDING")
            .exclude(requested_by=request.user)
            .count()
        )
    return {"unread": count}


@login_required
@transaction.atomic
def access(request, pk):
    if not is_manager(request.user):
        raise PermissionDenied
    lease = get_object_or_404(
        Tenancy.objects.select_for_update(),
        pk=pk,
        unit__property__in=visible_properties(request.user),
    )
    account = getattr(lease, "portal", None)
    if account:
        if request.method == "POST":
            user = account.user
            if request.POST.get("action") != (
                "disable" if user.is_active else "enable"
            ):
                raise PermissionDenied
            user.is_active = not user.is_active
            user.save(update_fields=["is_active"])
            audit(request.user, lease, "PORTAL_ACCESS", enabled=user.is_active)
            messages.success(
                request,
                "Tenant sign-in enabled."
                if user.is_active
                else "Tenant sign-in suspended.",
            )
        return redirect("tenancy-statement", pk=pk)
    form = UserCreationForm(request.POST or None)
    if form.is_valid():
        user = form.save()
        PortalAccount.objects.create(tenancy=lease, user=user)
        audit(request.user, lease, "PORTAL_CREATED", account=user.pk)
        messages.success(
            request,
            f"Login created for {user.username}. Share the temporary password privately.",
        )
        return redirect("tenancy-statement", pk=pk)
    return render(
        request,
        "properties/form.html",
        dict(
            form=form,
            title="Create tenant login",
            subtitle=f"{lease} · This login can only access this agreement. The tenant must change the password at first sign-in.",
            cancel=f"/tenants/tenancies/{pk}/statement/",
        ),
    )


@login_required
def password(request):
    if not request.portal:
        raise PermissionDenied
    form = PasswordChangeForm(request.user, request.POST or None)
    if form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        request.portal.must_change = False
        request.portal.save(update_fields=["must_change"])
        messages.success(request, "Your password has changed.")
        return redirect("portal")
    return render(
        request,
        "properties/form.html",
        dict(
            title="Choose your own password",
            form=form,
            subtitle="Enter your current password, then choose a new one.",
        ),
    )


class RepairForm(forms.ModelForm):
    class Meta:
        model = MaintenanceRequest
        fields = ["description", "priority"]
        widgets = {
            "description": forms.Textarea(
                attrs={
                    "rows": 3,
                    "maxlength": 2000,
                    "placeholder": "What needs fixing and where?",
                }
            )
        }


@login_required
def home(request):
    if not request.portal:
        raise PermissionDenied
    lease = request.portal.tenancy
    form = RepairForm(request.POST or None)
    if form.is_valid():
        if lease.status != "ACTIVE":
            raise PermissionDenied
        repair = form.save(commit=False)
        repair.tenancy = lease
        repair.unit = lease.unit
        repair.property = lease.unit.property
        repair.reported_by = lease.tenant.full_name[:150]
        repair.save()
        messages.success(request, f"Maintenance request #{repair.pk} submitted.")
        return redirect("portal")
    today = timezone.localdate()
    bills = list(lease.rent_charges.order_by("due_date"))
    for b in bills:
        b.grace_left = (
            max((b.grace_deadline - today).days, 0)
            if b.balance and b.due_date <= today
            else None
        )
    return render(
        request,
        "portal/home.html",
        dict(
            lease=lease,
            sms_enabled=enabled(),
            sms_phone=uganda(lease.tenant.phone),
            form=form,
            bills=bills,
            total=sum(b.balance for b in bills if b.due_date <= today)
            + sum(b.late_fee_balance for b in bills),
            rent=sum(b.balance for b in bills if b.due_date <= today),
            fees=sum(b.late_fee_balance for b in bills),
            credit=sum(
                p.unallocated_amount for p in lease.payments.filter(status="VERIFIED")
            ),
            held=held(lease),
            due=upcoming(lease, today),
            payments=lease.payments.order_by("-pk"),
            mobile=MobileForm(initial={"phone": uganda(lease.tenant.phone)})
            if available()
            else None,
            awaiting=lease.attempts.filter(status__in=["PENDING", "REVIEW"]).exists(),
            attempts=lease.attempts.order_by("-pk")[:5],
        ),
    )


@login_required
@require_POST
def mobile_start(request):
    if not request.portal or not available():
        raise PermissionDenied
    form = MobileForm(request.POST)
    if form.is_valid():
        try:
            attempt = start(request.portal.tenancy, form.cleaned_data)
            if getattr(attempt, "authorization_url", None):
                return redirect(attempt.authorization_url)
            if getattr(attempt, "unconfirmed", False):
                messages.warning(
                    request,
                    "We could not confirm the phone prompt. Do not pay again while verification is pending.",
                )
                return redirect("portal")
            messages.info(
                request,
                "Check your phone. Your balance changes only after provider confirmation.",
            )
        except (ValueError, IntegrityError):
            messages.error(
                request,
                "Check your balance, registered phone and email, and pending requests before trying again.",
            )
    else:
        messages.error(
            request, "Enter a valid Uganda phone number, network and amount."
        )
    return redirect("portal")


@login_required
def agreement(request, pk):
    leases = (
        Tenancy.objects.filter(pk=request.portal.tenancy_id)
        if request.portal
        else Tenancy.objects.filter(unit__property__in=visible_properties(request.user))
    )
    lease = get_object_or_404(leases, pk=pk)
    if not lease.agreement_file:
        raise Http404
    try:
        return FileResponse(
            lease.agreement_file.open("rb"),
            as_attachment=True,
            content_type="application/octet-stream",
        )
    except FileNotFoundError:
        raise Http404


@login_required
@transaction.atomic
def inbox(request):
    if request.portal:
        notes = request.user.rental_notices.all()
        if request.method == "POST":
            notes.filter(read_at=None).update(read_at=timezone.now())
            return redirect("inbox")
        return render(request, "portal/inbox.html", dict(notes=notes))
    repairs = MaintenanceRequest.objects.filter(
        property__in=visible_properties(request.user), tenancy__isnull=False
    )
    if request.method == "POST":
        if not is_manager(request.user):
            raise PermissionDenied
        repair = get_object_or_404(
            repairs.select_for_update(), pk=request.POST.get("id")
        )
        status = request.POST.get("status")
        if status not in dict(repair.STATUS):
            raise PermissionDenied
        if status != repair.status:
            change_repair(request.user, repair, status)
            messages.success(request, "Maintenance status updated.")
        return redirect("inbox")
    return render(
        request,
        "portal/inbox.html",
        dict(
            pending=Payment.objects.filter(status="PENDING").count()
            if is_manager(request.user)
            else 0,
            payout_reviews=LandlordPayout.objects.filter(status="PENDING")
            .exclude(requested_by=request.user)
            .select_related("landlord", "property")
            if is_manager(request.user)
            else [],
            reviews=CollectionAttempt.objects.filter(status="REVIEW")
            if is_manager(request.user)
            else [],
            repairs=repairs.select_related("unit__property").order_by("-pk"),
            statuses=MaintenanceRequest.STATUS,
            manager=is_manager(request.user),
        ),
    )


@login_required
@require_POST
@transaction.atomic
def sms(request):
    if not request.portal:
        raise PermissionDenied
    account = PortalAccount.objects.select_for_update().get(user=request.user)
    phone = uganda(account.tenancy.tenant.phone)
    action = request.POST.get("action")
    if (
        action == "enable"
        and enabled()
        and phone
        and phone == request.POST.get("phone")
        and account.tenancy.status == "ACTIVE"
    ):
        account.sms_phone = phone
    elif action == "disable":
        account.sms_phone = ""
        account.remindersms_set.filter(status="QUEUED").update(status="SUPPRESSED")
    else:
        raise PermissionDenied
    account.save()
    audit(request.user, account, "SMS_CONSENT", enabled=bool(account.sms_phone))
    messages.success(request, "SMS preference saved.")
    return redirect("portal")


@login_required
@require_POST
def recheck(request, pk):
    if not is_manager(request.user) or not available():
        raise PermissionDenied
    attempt = get_object_or_404(CollectionAttempt, pk=pk, status="REVIEW")
    try:
        reconcile(pk, review=True)
    except (ConnectionError, TimeoutError, IntegrityError):
        messages.error(request, "Verification failed. Keep this payment under review.")
    else:
        attempt.refresh_from_db()
        audit(request.user, attempt, "PROVIDER_RECHECK", status=attempt.status)
        messages.info(request, f"Payment status · {attempt.status}")
    return redirect("inbox")
