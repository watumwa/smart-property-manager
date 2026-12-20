from datetime import timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import is_manager, visible_properties
from operations.models import AuditLog
from payments.models import BankTransaction
from payments.services import rebuild_allocations, record_cash_payment
from properties.models import Unit
from rent.models import LateFeeAssessment
from rent.periods import missing, snapshot
from rent.services import assess_late_fees, generate_charge_for_tenancy

from .forms import TenantForm
from movein.models import MoveIn
from movein.services import activate, coverage, settle
from movein.readiness import inspections_ready
from .models import DepositEntry, Tenancy, Tenant


def money(label, required=False):
    return forms.DecimalField(
        label=label,
        required=required,
        min_value=Decimal("0.01"),
        decimal_places=2,
        max_digits=14,
    )


class Agreement(forms.ModelForm):
    advance_months = forms.IntegerField(label="Rent periods requested upfront", min_value=1,
                                       max_value=120, initial=1, required=False)
    fee_label = forms.CharField(label="Additional fee description", max_length=100, required=False)
    fee = money("Additional move-in fee")
    initial_cash = money("Rent cash received now (pending verification)")
    deposit_cash = money("Deposit received now (manager only)")
    deposit_ref = forms.CharField(
        required=False, max_length=80, label="Deposit receipt reference"
    )
    due_day = forms.IntegerField(
        min_value=1,
        max_value=31,
        required=False,
        label="Fixed day (blank uses move-in day)",
    )

    class Meta:
        model = Tenancy
        fields = [
            "unit",
            "start_date",
            "end_date",
            "monthly_rent",
            "billing_mode",
            "due_day",
            "first_amount",
            "deposit_amount",
            "grace_days",
            "penalties_enabled",
            "daily_late_fee",
            "late_fee_cap",
            "agreement_file",
        ]
        widgets = {
            k: forms.DateInput(attrs={"type": "date"})
            for k in ("start_date", "end_date")
        }
        labels = {
            "first_amount": "Agreed first rent if billing day differs",
            "deposit_amount": "Deposit required",
            "start_date": "Move-in date",
        }

    def clean(self):
        data = super().clean()
        start = data.get("start_date")
        if not start:
            self.add_error(
                "start_date", "Enter the confirmed move-in date."
            )
        elif (
            data.get("due_day")
            and data["due_day"] != start.day
            and data.get("first_amount") is None
        ):
            self.add_error(
                "first_amount",
                "Agree the rent from move-in through the day before next month’s fixed date.",
            )
        if data.get("end_date") and data["end_date"] < timezone.localdate():
            self.add_error("end_date", "This agreement has already ended.")
        if data.get("deposit_cash") and not data.get("deposit_ref"):
            self.add_error("deposit_ref", "Enter the unique deposit receipt reference.")
        if not data.get("monthly_rent"):
            self.add_error("monthly_rent", "Enter a positive rent.")
        months = data.get("advance_months") or 1
        if data.get("fee") and not data.get("fee_label"):
            self.add_error("fee_label", "Describe the additional fee.")
        if start and data.get("end_date") and months > 1:
            from rent.services import safe_due_date
            year, offset = divmod(start.month + months - 2, 12)
            if start.year + year > 9998 or safe_due_date(start.year + year, offset + 1, data.get("due_day") or start.day) > data["end_date"]:
                self.add_error("advance_months", "Requested periods exceed the agreement.")
        return data


def audit(user, obj, action, reason="", **details):
    AuditLog.objects.create(
        user=user,
        model_name=obj.__class__.__name__,
        record_id=str(obj.pk),
        action=action,
        details=dict(reason=reason, **details),
    )


def held(lease):
    return sum(
        (d.amount if d.kind == "RECEIPT" else -d.amount for d in lease.deposits.all()),
        Decimal(0),
    )


def deposit(user, lease, kind, amount, reference, reason):
    if not is_manager(user):
        raise PermissionDenied
    if (
        kind not in dict(DepositEntry._meta.get_field("kind").choices)
        or not reference
        or len(reference) > 80
    ):
        raise ValueError("Check deposit type and receipt reference.")
    balance = held(lease) + (amount if kind == "RECEIPT" else -amount)
    if not 0 <= balance <= lease.deposit_amount:
        raise ValueError("Deposit would exceed the agreement or available funds.")
    entry = lease.deposits.create(
        kind=kind, amount=amount, reference=reference, reason=reason, actor=user
    )
    audit(user, entry, kind, reason, amount=str(amount), lease=lease.pk)


@login_required
def onboard(request, existing=False):
    allowed = visible_properties(request.user)
    data = request.POST if request.method == "POST" else None
    tenant = TenantForm(data)
    form = Agreement(data, request.FILES or None)
    form.fields["unit"].queryset = (
        Unit.objects.filter(
            property__in=allowed, property__status="ACTIVE", status="VACANT"
        )
        .exclude(tenancies__status="ACTIVE")
        .exclude(pk__in=Tenancy.objects.filter(status="PENDING", move_in__isnull=False).values("unit_id"))
        .select_related("property")
    )
    manager = is_manager(request.user)
    if not manager:
        for key in ("deposit_cash", "deposit_ref"):
            form.fields.pop(key)
    if existing:
        options = (
            Tenant.objects.all()
            if manager
            else Tenant.objects.filter(tenancies__unit__property__in=allowed).distinct()
        )
        form.fields["tenant"] = forms.ModelChoiceField(queryset=options)
    person_valid = existing or tenant.is_valid()
    form.fields["start_date"].required = True
    if existing:
        form.order_fields(["tenant"])
    if form.is_valid() and person_valid:
        try:
            with transaction.atomic():
                unit = Unit.objects.select_for_update().get(pk=form.instance.unit_id)
                start = form.instance.start_date
                if not 1900 <= start.year <= 9988:
                    raise ValueError("Check the move-in year.")
                if (
                    start.replace(day=1) < timezone.localdate().replace(day=1)
                    and not manager
                ):
                    raise ValueError("Only managers can confirm prior months.")
                if (
                    unit.status != "VACANT"
                    or unit.tenancies.filter(
                        Q(status="ACTIVE") | Q(status="PENDING", move_in__isnull=False) | (Q(status="ENDED", end_date__gte=start) & ~Q(move_in__cancelled=True))
                    ).exists()
                ):
                    raise ValueError(
                        "Unit unavailable or dates overlap a prior agreement."
                    )
                lease = form.save(commit=False)
                d = form.cleaned_data
                lease.tenant = d["tenant"] if existing else tenant.save()
                lease.recovery_from = start.replace(day=1)
                scheduled = start > timezone.localdate()
                if scheduled:
                    lease.status = "PENDING"
                lease.full_clean()
                if "confirm" not in request.POST:
                    raise ValueError("Confirm the terms and all periods from move-in.")
                lease.save()
                snapshot(lease, lease.recovery_from, lease.monthly_rent)
                months = d.get("advance_months") or 1
                first = lease.first_amount if lease.first_amount is not None else lease.monthly_rent
                MoveIn.objects.create(tenancy=lease, months=months,
                    rent_target=first + (months - 1) * lease.monthly_rent,
                    fee_label=d.get("fee_label", ""), fee=d.get("fee") or 0)
                if not scheduled:
                    unit.status = "OCCUPIED"
                    unit.save(update_fields=["status"])
                for month, _ in missing(lease, timezone.localdate()):
                    generate_charge_for_tenancy(lease, month)
                if d.get("initial_cash"):
                    record_cash_payment(
                        lease, d["initial_cash"], timezone.now(), request.user
                    )
                if d.get("deposit_cash"):
                    deposit(
                        request.user,
                        lease,
                        "RECEIPT",
                        d["deposit_cash"],
                        d["deposit_ref"],
                        "Opening deposit",
                    )
                audit(request.user, lease, "RESERVE" if scheduled else "ACTIVATE", start=str(start), months=months)
                messages.success(
                    request,
                    f"{lease.unit} assigned to {lease.tenant}. "
                    + (
                        "Cash is pending separate verification."
                        if d.get("initial_cash")
                        else ("Move-in scheduled." if scheduled else "Agreement activated.")
                    ),
                )
                return redirect("tenancy-statement", pk=lease.pk)
        except IntegrityError:
            form.add_error(
                None,
                "Unit or deposit reference has already been used. No changes saved.",
            )
        except (ValueError, forms.ValidationError) as exc:
            form.add_error(None, str(exc))
    return render(
        request,
        "tenants/onboard.html",
        dict(
            form=form,
            tenant=None if existing else tenant,
            rates={u.pk: str(u.monthly_rent) for u in form.fields["unit"].queryset},
            today=timezone.localdate(),
        ),
    )


def account_context(lease, user):
    ready = inspections_ready()
    return dict(
        vacating=ready and lease.vacate_notices.filter(withdrawn=False).exists(),
        inspecting=ready and lease.inspections.filter(superseded=False).exists(),
        outgoing=ready and lease.inspections.filter(stage="OUT", superseded=False).exists(),
        advance=coverage(lease),
        manager=is_manager(user),
        held=held(lease),
        entries=lease.deposits.order_by("-pk"),
        fees=LateFeeAssessment.objects.filter(rent_charge__tenancy=lease).order_by(
            "-assessment_date"
        ),
    )


@transaction.atomic
def adjust(user, pk, data, *, clearance=None):
    if not is_manager(user):
        raise PermissionDenied
    lease = get_object_or_404(
        Tenancy.objects.select_for_update(),
        pk=pk,
        unit__property__in=visible_properties(user),
    )
    action = data.get("action")
    reason = data.get("reason", "").strip()
    if not reason or len(reason) > 255:
        raise ValueError("A reason of up to 255 characters is required.")
    today = timezone.localdate()
    target = data.get("target", "")
    if action in ("REFUND", "DEDUCTION", "RECEIPT", "EXIT") and inspections_ready():
        pending = lease.vacate_notices.filter(withdrawn=False).exists()
        if action == "EXIT" and (pending or lease.inspections.filter(superseded=False).exists()):
            if not clearance or not lease.inspections.filter(
                pk=clearance, stage="OUT", superseded=False, settled_at__isnull=False
            ).exists():
                raise ValueError("Finish the move-out in Inspections and clearance.")
        if (pending and action in ("REFUND", "DEDUCTION")) or (
            action == "RECEIPT" and lease.inspections.filter(stage="OUT", superseded=False).exists()
        ):
            raise ValueError("Use Inspections and clearance to settle this deposit.")
    if action == "ACTIVATE":
        if not activate(pk, today, user):
            raise ValueError("Check the move-in date and unit availability.")
        return
    if action in ("RENT_REFUND", "FEE"):
        amount = money("Amount", True).clean(data.get("amount"))
        entry = settle(lease, user, action, amount, data.get("reference", "").strip(), reason, target)
        audit(user, entry, action, reason, amount=str(amount), lease=pk, reference=entry.reference)
        return
    if action == "CANCEL":
        if (lease.status != "PENDING" or not hasattr(lease, "move_in") or held(lease)
                or lease.payments.filter(status="PENDING").exists()
                or lease.attempts.filter(status__in=["PENDING","REVIEW"]).exists()):
            raise ValueError("Resolve payments and deposits before cancelling a scheduled move-in.")
        lease.status = "ENDED"
        lease.move_in.cancelled = True
        lease.move_in.save(update_fields=["cancelled", "updated_at"])
        lease.end_date = lease.start_date
        lease.save()
        audit(user, lease, action, reason)
        return
    if action == "CUTOVER":
        if lease.status != "ACTIVE" or lease.recovery_from or not lease.start_date:
            raise ValueError("Only active legacy agreements with known dates qualify.")
        month = forms.DateField().clean(data.get("month", "") + "-01")
        if month < lease.start_date.replace(day=1) or month > today:
            raise ValueError("Choose a month between move-in and today.")
        if lease.rent_charges.filter(billing_month__gte=month).exists():
            raise ValueError("Start after the latest billed period.")
        lease.recovery_from = month
        lease.save(update_fields=["recovery_from"])
        snapshot(lease, month, lease.monthly_rent)
        audit(
            user, lease, action, reason, month=str(month), rate=str(lease.monthly_rent)
        )
        return
    if action in ("RECEIPT", "REFUND", "DEDUCTION", "RATE"):
        amount = money("Amount", True).clean(data.get("amount"))
        if action != "RATE":
            if lease.status != "ACTIVE" and not (lease.status == "PENDING" and hasattr(lease, "move_in")):
                raise ValueError("This lease is closed.")
            deposit(
                user, lease, action, amount, data.get("reference", "").strip(), reason
            )
            return
        month = forms.DateField().clean(data.get("month", "") + "-01")
        if (
            lease.status != "ACTIVE"
            or month <= today
            or lease.rent_charges.filter(billing_month__gte=month).exists()
            or not lease.recovery_from
        ):
            raise ValueError(
                "Choose a future unbilled month on an agreement with confirmed terms."
            )
        snapshot(lease, month, amount)
        audit(user, lease, action, reason, effective=str(month), amount=str(amount))
    elif action == "WAIVE":
        from rent.models import LateFeeAssessment

        fee = get_object_or_404(
            LateFeeAssessment.objects.select_for_update(),
            pk=int(target),
            rent_charge__tenancy=lease,
            status="ACTIVE",
        )
        if fee.amount_paid:
            raise ValueError("Only unpaid daily fees may be waived.")
        fee.status = "WAIVED"
        fee.changed_by = user
        fee.changed_at = timezone.now()
        fee.change_reason = reason
        fee.save()
        fee.rent_charge.refresh_status()
        audit(user, fee, action, reason, amount=str(fee.amount))
    elif action in ("REVERSE", "REJECT"):
        payment = get_object_or_404(
            lease.payments.select_for_update(),
            pk=int(target),
            status="VERIFIED" if action == "REVERSE" else "PENDING",
        )
        if payment.refunds.exists():
            raise ValueError("Cannot reverse a payment with a recorded refund.")
        if payment.method == "MOBILE":
            raise ValueError("Resolve provider payments through settlement review.")
        payment.status = "REVERSED" if action == "REVERSE" else "REJECTED"
        payment.save(update_fields=["status", "updated_at"])
        if payment.bank_reference:
            BankTransaction.objects.filter(matched_payment=payment).update(
                matched_payment=None, reconciliation_status="UNMATCHED"
            )
            audit(
                user,
                payment,
                "UNMATCH",
                reason,
                reference=payment.bank_reference,
                previous_note=payment.source_note,
            )
            payment.source_note = ("Original bank reference " + payment.bank_reference)[
                :255
            ]
            payment.bank_reference = None
            payment.save(update_fields=["bank_reference", "source_note"])
        audit(user, payment, action, reason, amount=str(payment.amount))
        if action == "REVERSE":
            rebuild_allocations(lease, user, restore=True)
            assess_late_fees(tenancy=lease)
    elif action == "EXIT":
        if (
            lease.status != "ACTIVE"
            or not lease.start_date
            or lease.start_date > today
            or lease.attempts.filter(status__in=["PENDING", "REVIEW"]).exists()
            or held(lease)
            or lease.payments.filter(status="PENDING").exists()
            or lease.rent_charges.filter(period_start__gt=today).exists()
        ):
            raise ValueError(
                "Resolve pending payments, future bills and held deposits before closing an active agreement."
            )
        for month, _ in missing(lease, today):
            generate_charge_for_tenancy(lease, month)
        lease.end_date = min(today, lease.end_date or today)
        lease.status = "ENDED"
        lease.save()
        for charge in lease.rent_charges.filter(period_end__gt=lease.end_date):
            charge.period_end = lease.end_date
            if lease.billing_mode == "ARREARS":
                charge.due_date = lease.end_date + timedelta(days=1)
            charge.save()
        assess_late_fees(tenancy=lease)
        Unit.objects.filter(pk=lease.unit_id, status="OCCUPIED").update(status="VACANT")
        audit(user, lease, action, reason, end=str(lease.end_date))
    else:
        raise ValueError("Unknown account action.")


@login_required
@require_POST
def change(request, pk):
    try:
        adjust(request.user, pk, request.POST)
        from uuid import uuid4

        from .notices import notify

        label = {
            "ACTIVATE": "Move-in activated",
            "CANCEL": "Move-in cancelled",
            "RENT_REFUND": "Unused rent refunded",
            "FEE": "Move-in fee received",
            "REVERSE": "Payment reversed",
            "REJECT": "Payment rejected",
            "WAIVE": "Daily fee waived",
            "RATE": "Rent change scheduled",
            "EXIT": "Tenancy closed",
            "REFUND": "Deposit refunded",
            "DEDUCTION": "Deposit deduction recorded",
            "RECEIPT": "Deposit received",
            "CUTOVER": "Billing recovery scheduled",
        }.get(request.POST.get("action"), "Account updated")
        notify(pk, str(uuid4()), label + ". View your statement for details.")
        messages.success(request, label + ".")
    except IntegrityError:
        messages.error(request, "Duplicate entry. No changes saved.")
    except (ValueError, forms.ValidationError) as exc:
        messages.error(request, str(exc))
    return redirect("tenancy-statement", pk=pk)
