from django.utils import timezone

from rent.periods import period
from rent.services import next_month_date

from .models import Notice, PortalAccount


def notify(lease_id, event, message):
    account = PortalAccount.objects.filter(
        tenancy_id=lease_id, user__is_active=True
    ).first()
    if account:
        Notice.objects.get_or_create(
            user_id=account.user_id, event=event, defaults={"message": message}
        )


def upcoming(lease, today):
    if lease.status != "ACTIVE" or not lease.start_date:
        return None
    month = today.replace(day=1)
    dates = list(
        lease.rent_charges.filter(due_date__gte=today).values_list(
            "due_date", flat=True
        )
    )
    for _ in range(3):
        values = period(lease, month)
        if (
            values
            and values["due_date"] >= today
            and not lease.rent_charges.filter(billing_month=month).exists()
        ):
            dates.append(values["due_date"])
        month = next_month_date(month, 1)
    return min(dates, default=None)


def reminders(today=None):
    today = today or timezone.localdate()
    for account in PortalAccount.objects.filter(user__is_active=True).select_related(
        "tenancy"
    ):
        lease = account.tenancy
        due = upcoming(lease, today)
        if due and (due - today).days in (7, 3, 0):
            bill = lease.rent_charges.filter(due_date=due).first()
            if not bill or bill.balance:
                notify(
                    lease.pk,
                    f"due-{due}-{today}",
                    f"Rent is scheduled for {due:%d %b %Y}. Check your account for credits and payments.",
                )
        for bill in lease.rent_charges.filter(due_date__lt=today):
            days = (today - bill.grace_deadline).days
            if bill.balance and days >= 0 and (days in (0, 1) or days % 7 == 0):
                text = "Grace ends today" if days == 0 else "Rent is overdue"
                notify(
                    lease.pk,
                    f"late-{bill.pk}-{today}",
                    f"{text} for {bill.due_date:%d %b %Y}. Check your statement for outstanding charges.",
                )
