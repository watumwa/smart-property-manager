from decimal import Decimal

from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from operations.models import AuditLog
from properties.models import Unit
from rent.periods import missing, period
from rent.services import generate_charge_for_tenancy, next_month_date
from tenants.models import Tenancy

from .models import Settlement

ZERO = Decimal("0.00")
SCHEDULED = Q(status="PENDING", move_in__isnull=False, start_date__isnull=False)
PAYABLE = (Q(status__in=("ACTIVE", "ENDED")) | SCHEDULED) & ~Q(move_in__cancelled=True)


def eligible(lease):
    if getattr(getattr(lease, "move_in", None), "cancelled", False):
        return False
    return lease.status in ("ACTIVE", "ENDED") or (
        lease.status == "PENDING" and lease.start_date and hasattr(lease, "move_in")
    )


def coverage(lease):
    """Project rent only. Posted bills already consume verified credit."""
    from payments.models import PaymentAllocation

    payments = lease.payments.filter(status="VERIFIED")
    gross = payments.aggregate(v=Sum("amount"))["v"] or ZERO
    refunded = lease.settlements.filter(kind="RENT_REFUND").aggregate(v=Sum("amount"))["v"] or ZERO
    used = PaymentAllocation.objects.filter(payment__in=payments).aggregate(v=Sum("allocated_amount"))["v"] or ZERO
    credit = gross - refunded - used
    plan = getattr(lease, "move_in", None)
    result = dict(credit=credit, through=None, due=None, remaining=None, refunded=refunded,
                  plan=plan, rent_gap=None, fee_gap=ZERO)
    if plan:
        result["rent_gap"] = max(ZERO, plan.rent_target - gross + refunded)
        fees = lease.settlements.filter(kind="FEE").aggregate(v=Sum("amount"))["v"] or ZERO
        result["fee_gap"] = plan.fee - fees
    if not lease.start_date or not eligible(lease):
        return result
    posted = {b.billing_month: b for b in lease.rent_charges.annotate(
        applied=Sum("allocations__allocated_amount", filter=Q(allocations__retired_at__isnull=True))
    ).order_by("billing_month")}
    month = lease.recovery_from or min(posted, default=timezone.localdate().replace(day=1))
    month = max(month, lease.start_date.replace(day=1))
    # Bound projections for legacy zero-rent agreements and unusually large credits.
    for _ in range(len(posted) + 120):
        if lease.end_date and month > lease.end_date:
            break
        bill = posted.get(month)
        if bill:
            end, due, balance = bill.period_end, bill.due_date, bill.amount - (bill.applied or ZERO)
        elif lease.status == "ENDED":
            break
        else:
            values = period(lease, month)
            if not values:
                break
            end, due = values["period_end"], values["due_date"]
            balance = values["amount"] - credit
            credit = max(ZERO, -balance)
        if balance > 0:
            result.update(due=due, remaining=balance, projected=bill is None)
            break
        result["through"] = end
        month = next_month_date(month, 1)
    else:
        result["limited"] = True
    return result


@transaction.atomic
def activate(pk, today, actor=None):
    lease = Tenancy.objects.select_for_update().get(pk=pk)
    if lease.status != "PENDING" or not hasattr(lease, "move_in") or lease.start_date > today:
        return False
    unit = Unit.objects.select_for_update().get(pk=lease.unit_id)
    if unit.status != "VACANT" or unit.tenancies.filter(status="ACTIVE").exists():
        return False
    lease.status = "ACTIVE"
    lease.save(update_fields=["status", "updated_at"])
    unit.status = "OCCUPIED"
    unit.save(update_fields=["status", "updated_at"])
    for month, _ in missing(lease, today):
        generate_charge_for_tenancy(lease, month)
    AuditLog.objects.create(user=actor, model_name="Tenancy", record_id=str(pk), action="ACTIVATE")
    return True


def activate_due(today):
    ids = Tenancy.objects.filter(SCHEDULED, start_date__lte=today).values_list("pk", flat=True)
    for pk in list(ids):
        activate(pk, today)


def settle(lease, user, action, amount, reference, reason, target):
    # Called under the tenancy row lock in workflow.adjust.
    if not reference or len(reference) > 80:
        raise ValueError("Enter a unique transaction reference.")
    payment = None
    if action == "RENT_REFUND":
        if lease.status != "ENDED" or lease.payments.filter(status="PENDING").exists():
            raise ValueError("Close the agreement and resolve pending payments first.")
        if not str(target).isdecimal():
            raise ValueError("Choose a verified receipt.")
        payment = lease.payments.select_for_update().filter(pk=target, status="VERIFIED").first()
        if not payment or amount > payment.unallocated_amount:
            raise ValueError("Refund exceeds the unused credit on this receipt.")
        if any(b.total_balance for b in lease.rent_charges.all()):
            raise ValueError("Resolve outstanding charges before refunding rent.")
    elif action != "FEE" or amount > coverage(lease)["fee_gap"]:
        raise ValueError("Amount exceeds the unpaid move-in fee.")
    return Settlement.objects.create(tenancy=lease, actor=user, payment=payment, kind=action,
                                     amount=amount, reference=reference, reason=reason)
