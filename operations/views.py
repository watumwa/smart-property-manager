from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core.access import is_manager, visible_properties
from properties.models import Property
from tenants.notices import notify
from tenants.workflow import audit

from .forms import BillForm, ExpenseForm, RepairForm
from .models import Expense, MaintenanceRequest, UtilityBill

REGISTERS = {
    "expenses": (ExpenseForm, "Expense", Expense.STATUS),
    "utilities": (
        BillForm,
        "Utility bill",
        [("PENDING", "Pending"), ("PAID", "Paid"), ("CANCELLED", "Cancelled")],
    ),
    "maintenance": (RepairForm, "Maintenance request", MaintenanceRequest.STATUS),
}
FLOW = {
    "OPEN": ["REVIEW", "APPROVED", "IN_PROGRESS", "CANCELLED"],
    "REVIEW": ["APPROVED", "IN_PROGRESS", "CANCELLED"],
    "APPROVED": ["IN_PROGRESS", "CANCELLED"],
    "IN_PROGRESS": ["COMPLETED", "CANCELLED"],
}


def records(user, kind):
    if kind not in REGISTERS:
        raise Http404
    return REGISTERS[kind][0]._meta.model.objects.filter(
        property__in=visible_properties(user)
    )


def editable(row):
    if isinstance(row, MaintenanceRequest):
        return row.status in FLOW
    if isinstance(row, Expense):
        return row.status == "PENDING" and not (row.utility_id or row.repair_id)
    return row.status == "PENDING" and (
        not hasattr(row, "expense") or row.expense.status == "REJECTED"
    )


def actions(row):
    if isinstance(row, Expense):
        return {
            "PENDING": [("APPROVED", "Approve"), ("REJECTED", "Reject")],
            "APPROVED": [("PAID", "Record payment")],
        }.get(row.status, [])
    if isinstance(row, UtilityBill):
        if not editable(row):
            return []
        return [
            ("SUBMIT", "Submit expense")
            if row.payer == "LANDLORD"
            else ("PAID", "Record settlement"),
            ("CANCELLED", "Cancel bill"),
        ]
    if (
        row.status == "COMPLETED"
        and row.actual_cost
        and (not hasattr(row, "expense") or row.expense.status == "REJECTED")
    ):
        return [("SUBMIT", "Submit expense")]
    return [
        (s, dict(row.STATUS)[s])
        for s in FLOW.get(row.status, [])
        if s != "COMPLETED" or row.actual_cost is not None
    ]


@login_required
def register(request, kind):
    qs = records(request.user, kind).select_related("property")
    _, label, states = REGISTERS[kind]
    query = request.GET.get("q", "").strip()
    state = request.GET.get("state", "")
    if state:
        qs = qs.filter(status=state)
    search = Q(property__name__icontains=query)
    if kind == "expenses":
        search |= (
            Q(category__icontains=query)
            | Q(description__icontains=query)
            | Q(reference__icontains=query)
        )
        qs = qs.select_related("submitted_by", "approved_by")
    else:
        qs = qs.select_related("unit__property", "expense")
        search |= Q(unit__unit_number__icontains=query)
        if kind == "utilities":
            qs = qs.select_related("tenancy__tenant")
            search |= (
                Q(account_or_meter_number__icontains=query)
                | Q(tenancy__tenant__full_name__icontains=query)
                | Q(reference__icontains=query)
            )
        else:
            qs = qs.select_related("assigned_to")
            search |= Q(description__icontains=query) | Q(reported_by__icontains=query)
    if query.startswith("#") and len(query) <= 19 and query[1:].isdecimal():
        search = Q(pk=int(query[1:]))
    if query:
        qs = qs.filter(search)
    page = Paginator(qs.order_by("-updated_at", "-pk"), 20).get_page(
        request.GET.get("page")
    )
    manager = is_manager(request.user)
    for row in page:
        row.can_edit = manager and editable(row)
        row.actions = actions(row) if manager else []
        if kind == "expenses" and row.submitted_by_id == request.user.pk:
            row.actions = [a for a in row.actions if a[0] != "APPROVED"]
        row.state = dict(states).get(row.status, row.status)
    return render(
        request,
        "operations/register.html",
        dict(
            page=page,
            kind=kind,
            label=label,
            states=states,
            q=query,
            state=state,
            today=timezone.localdate(),
            can_add=manager or kind != "utilities",
        ),
    )


def announce(row):
    if isinstance(row, UtilityBill) and row.tenancy_id:
        notify(
            row.tenancy_id,
            f"utility-{row.pk}-{row.updated_at}",
            f"{row.get_utility_type_display()} bill #{row.pk} · {row.status.lower()} · UGX {row.amount:,.0f} · due {row.due_date:%d %b %Y}.",
        )


@login_required
@transaction.atomic
def edit(request, kind, pk=None):
    qs = records(request.user, kind)
    if (pk or kind == "utilities") and not is_manager(request.user):
        raise PermissionDenied
    row = get_object_or_404(qs.select_for_update(), pk=pk) if pk else None
    if row and not editable(row):
        raise PermissionDenied
    cls, label, _ = REGISTERS[kind]
    form = cls(
        request.POST if request.method == "POST" else None,
        user=request.user,
        instance=row,
    )
    if form.is_valid():
        obj = form.save(commit=False)
        if kind == "expenses":
            obj.submitted_by = request.user
        obj.save()
        audit(request.user, obj, "EDIT" if pk else "CREATE", fields=form.changed_data)
        announce(obj)
        messages.success(request, f"{label} #{obj.pk} saved.")
        return redirect("register", kind)
    return render(
        request,
        "properties/form.html",
        dict(
            form=form,
            title=("Edit " if pk else "Add ") + label.lower(),
            subtitle={
                "expenses": "Submit a cost for manager approval. Only paid expenses affect statements.",
                "utilities": "Tenant bills appear in the portal separately from rent. Cancel and reissue to change payer.",
                "maintenance": "Describe the fault, choose a priority and assign a member of staff.",
            }[kind],
            cancel=reverse("register", args=[kind]),
        ),
    )


def change_repair(user, row, status):
    if status not in dict(actions(row)) or status == "SUBMIT":
        raise PermissionDenied
    row.status = status
    if status == "COMPLETED":
        row.completed_at = timezone.now()
    row.save()
    audit(user, row, "REPAIR_STATUS", status=status)
    if row.tenancy_id:
        notify(
            row.tenancy_id,
            f"repair-{row.pk}-{status}",
            f"Maintenance #{row.pk} · {row.get_status_display()}",
        )


def submit(user, row):
    bill = isinstance(row, UtilityBill)
    cost = getattr(row, "expense", None) or Expense(property=row.property)
    if bill:
        cost.utility = row
        cost.category = "Utilities"
        cost.description = (
            f"{row.get_utility_type_display()} #{row.pk} · {row.billing_period:%b %Y}"
        )
        cost.amount = row.amount
    else:
        cost.repair = row
        cost.category = "Maintenance"
        cost.description = f"Repair #{row.pk} · {row.description}"[:255]
        cost.amount = row.actual_cost
    cost.status = "PENDING"
    cost.submitted_by = user
    cost.incurred_on = timezone.localdate()
    cost.save()
    audit(user, cost, "SUBMIT", source=cost.description, amount=str(cost.amount))


@login_required
@require_POST
@transaction.atomic
def transition(request, kind, pk):
    if not is_manager(request.user):
        raise PermissionDenied
    row = get_object_or_404(records(request.user, kind).select_for_update(), pk=pk)
    status = request.POST.get("status")
    if status not in dict(actions(row)):
        raise PermissionDenied
    if status == "SUBMIT":
        submit(request.user, row)
        messages.success(request, "Sent to Expenses for approval.")
        return redirect("register", "expenses")
    if kind == "maintenance":
        change_repair(request.user, row, status)
    else:
        if status == "APPROVED":
            if row.submitted_by_id == request.user.pk:
                raise PermissionDenied
            row.approved_by = request.user
        if status == "PAID":
            ref = request.POST.get("reference", "").strip()
            if not 1 <= len(ref) <= 100:
                messages.error(
                    request,
                    "Enter a receipt or transaction reference of up to 100 characters.",
                )
                return redirect("register", kind)
            row.reference = ref
            row.paid_at = timezone.now()
            if kind == "expenses":
                Property.objects.select_for_update().get(pk=row.property_id)
            if kind == "expenses" and row.utility_id:
                bill = get_object_or_404(
                    UtilityBill.objects.select_for_update(),
                    pk=row.utility_id,
                    status="PENDING",
                    property=row.property,
                    payer="LANDLORD",
                    amount=row.amount,
                )
                bill.status = "PAID"
                bill.reference = ref
                bill.paid_at = row.paid_at
                bill.save()
                audit(request.user, bill, "PAID", expense=row.pk)
        row.status = status
        row.save()
        audit(request.user, row, status, reference=row.reference)
        announce(row)
    messages.success(request, f"{REGISTERS[kind][1]} #{pk} updated.")
    return redirect("register", kind)
