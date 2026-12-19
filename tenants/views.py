from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, render

from core.access import visible_properties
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
    return render(request, "tenants/list.html", {"tenants": tenants})


@login_required
def tenancy_statement(request, pk):
    tenancy = get_object_or_404(
        Tenancy.objects.select_related("tenant", "unit__property"),
        pk=pk,
        unit__property__in=visible_properties(request.user),
    )
    charges = list(
        RentCharge.objects.filter(tenancy=tenancy)
        .prefetch_related("allocations", "late_fee_assessments__allocations")
        .order_by("due_date", "id")
    )
    payments = list(
        Payment.objects.filter(tenancy=tenancy)
        .select_related("verified_by", "recorded_by")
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
    return render(request, "tenants/statement.html", context)
