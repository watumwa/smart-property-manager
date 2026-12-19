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
from operations.models import MaintenanceRequest
from payments.mobile import MobileForm, available, start
from payments.models import CollectionAttempt, Payment

from .models import PortalAccount, Tenancy
from .notices import notify, upcoming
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
        if name == "logout":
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
            mobile=MobileForm() if available() else None,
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
            start(request.portal.tenancy, form.cleaned_data)
            messages.info(
                request,
                "Check your phone. Your balance changes only after provider confirmation.",
            )
        except (ValueError, IntegrityError):
            messages.error(
                request, "Check the amount and any pending request before trying again."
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
            repair.status = status
            repair.completed_at = timezone.now() if status == "COMPLETED" else None
            repair.save()
            audit(request.user, repair, "REPAIR_STATUS", status=status)
            notify(
                repair.tenancy_id,
                f"repair-{repair.pk}-{repair.updated_at}",
                f"Maintenance #{repair.pk} · {repair.get_status_display()}",
            )
            messages.success(request, "Maintenance status updated.")
        return redirect("inbox")
    return render(
        request,
        "portal/inbox.html",
        dict(
            pending=Payment.objects.filter(status="PENDING").count()
            if is_manager(request.user)
            else 0,
            reviews=CollectionAttempt.objects.filter(status="REVIEW")
            if is_manager(request.user)
            else [],
            repairs=repairs.select_related("unit__property").order_by("-pk"),
            statuses=MaintenanceRequest.STATUS,
            manager=is_manager(request.user),
        ),
    )
