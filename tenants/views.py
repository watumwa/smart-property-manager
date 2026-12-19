from decimal import Decimal
import csv
from django.http import HttpResponse
from django.utils.dateparse import parse_date

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, render

from core.access import is_manager, visible_properties
from payments.models import Payment
from rent.models import RentCharge

from .models import Tenancy, Tenant
from .workflow import account_context


@login_required
def tenant_list(request):
    allowed = visible_properties(request.user)
    visible_tenancies = Tenancy.objects.filter(
        unit__property__in=allowed
    ).select_related("unit__property")
    state = request.GET.get("state", "")
    if state in dict(Tenancy.STATUS):
        visible_tenancies = visible_tenancies.filter(status=state)
    else:
        state = ""
    tenants = (
        Tenant.objects.filter(tenancies__unit__property__in=allowed)
        .distinct()
        .prefetch_related(
            Prefetch(
                "tenancies",
                queryset=visible_tenancies,
                to_attr="visible_tenancies",
            )
        )
    )
    q = request.GET.get("q", "").strip()
    if is_manager(request.user):
        tenants = Tenant.objects.prefetch_related(
            Prefetch(
                "tenancies", queryset=visible_tenancies, to_attr="visible_tenancies"
            )
        )
    if state:
        tenants = tenants.filter(tenancies__in=visible_tenancies).distinct()
    if q:
        tenants = tenants.filter(
            Q(full_name__icontains=q)
            | Q(phone__icontains=q)
            | Q(
                tenancies__in=visible_tenancies.filter(
                    Q(payment_reference__icontains=q)
                    | Q(unit__unit_number__icontains=q)
                )
            )
        ).distinct()
    sort = request.GET.get("sort", "name")
    ordering = {"name": "full_name", "reverse": "-full_name", "recent": "-pk"}
    if sort not in ordering:
        sort = "name"
    page = Paginator(tenants.order_by(ordering[sort], "pk"), 25).get_page(
        request.GET.get("page")
    )
    return render(
        request,
        "tenants/list.html",
        dict(
            tenants=page,
            manager=is_manager(request.user),
            q=q,
            sort=sort,
            state=state,
            states=Tenancy.STATUS,
        ),
    )


@login_required
def tenancy_statement(request, pk):
    tenancy = get_object_or_404(
        Tenancy.objects.select_related("tenant", "unit__property"),
        pk=pk,
        **(
            {"id": request.portal.tenancy_id}
            if request.portal
            else {"unit__property__in": visible_properties(request.user)}
        ),
    )
    charges = list(
        RentCharge.objects.filter(tenancy=tenancy)
        .prefetch_related("allocations", "late_fee_assessments__allocations")
        .order_by("due_date", "id")
    )
    payments = list(
        Payment.objects.filter(tenancy=tenancy)
        .select_related("verified_by", "recorded_by")
        .prefetch_related("refunds")
        .order_by("-payment_date", "-id")
    )
    verified_payments = [
        payment for payment in payments if payment.status == "VERIFIED"
    ]
    context = {
        **account_context(tenancy, request.user),
        "tenancy": tenancy,
        "charges": charges,
        "payments": payments,
        "rent_total": sum((charge.amount for charge in charges), Decimal("0.00")),
        "late_fee_total": sum(
            (charge.late_fee_total for charge in charges), Decimal("0.00")
        ),
        "outstanding_total": sum(
            (charge.total_balance for charge in charges), Decimal("0.00")
        ),
        "verified_total": sum(
            (payment.amount for payment in verified_payments), Decimal("0.00")
        ),
        "credit_total": sum(
            (payment.unallocated_amount for payment in verified_payments),
            Decimal("0.00"),
        ),
    }
    def read_date(key):
        try:
            return parse_date(request.GET.get(key, ""))
        except ValueError:
            return None

    start, end = read_date("start"), read_date("end")
    method = request.GET.get("method", "")
    status = request.GET.get("status", "")
    filtered = [
        p for p in payments
        if (not start or (p.payment_date and p.payment_date.date() >= start))
        and (not end or (p.payment_date and p.payment_date.date() <= end))
        and (not method or p.method == method)
        and (not status or p.status == status)
    ]
    context.update(
        payments=filtered, start=start, end=end, selected_method=method,
        selected_status=status,
        methods=sorted({(p.method, p.get_method_display()) for p in payments}),
        statuses=sorted({(p.status, p.get_status_display()) for p in payments}),
        filtered_verified=sum((p.amount for p in filtered if p.status == "VERIFIED"), Decimal("0")),
        filtered_pending=sum((p.amount for p in filtered if p.status == "PENDING"), Decimal("0")),
        settled_count=sum(c.total_balance == 0 for c in charges),
        charge_count=len(charges),
    )
    if request.GET.get("export") == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="tenant-payments-{tenancy.pk}.csv"'
        response["Cache-Control"] = "no-store"
        writer = csv.writer(response)
        writer.writerow(["Payment date", "Reference", "Method", "Amount UGX", "Status", "Refunded UGX", "Unused credit UGX"])
        def safe(value):
            value = str(value)
            return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value
        for p in filtered:
            writer.writerow([p.payment_date.isoformat() if p.payment_date else "", safe(p.display_reference), safe(p.get_method_display()), p.amount, safe(p.get_status_display()), p.refunded_amount, p.unallocated_amount if p.status == "VERIFIED" else ""])
        return response
    return render(request, "tenants/statement.html", context)
