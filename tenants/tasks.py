import re
from base64 import b64encode
from datetime import timedelta
from urllib.parse import urlencode

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from core.providers import send, uganda

from .models import ReminderSMS


def enabled():
    return bool(
        settings.SMS_ENABLED
        and settings.TWILIO_AUTH_TOKEN
        and settings.TWILIO_FROM
        and re.fullmatch("AC[a-fA-F0-9]{32}", settings.TWILIO_ACCOUNT_SID)
    )


def twilio(sid="", body=None):
    account = settings.TWILIO_ACCOUNT_SID
    token = b64encode(f"{account}:{settings.TWILIO_AUTH_TOKEN}".encode()).decode()
    suffix = "/" + sid if sid else ""
    return send(
        "api.twilio.com",
        f"/2010-04-01/Accounts/{account}/Messages{suffix}.json",
        {
            "Authorization": "Basic " + token,
            "Content-Type": "application/x-www-form-urlencoded",
        },
        body,
    )


def dispatch(pk, today):
    if not ReminderSMS.objects.filter(pk=pk, status="QUEUED").update(
        status="SENDING", updated_at=timezone.now()
    ):
        return
    item = ReminderSMS.objects.select_related(
        "account__tenancy__tenant", "account__user"
    ).get(pk=pk)
    account = item.account
    lease = account.tenancy
    item.status = "SUPPRESSED"
    if (
        enabled()
        and item.day == today
        and account.user.is_active
        and lease.status == "ACTIVE"
        and account.sms_phone == item.phone == uganda(lease.tenant.phone)
        and item.phone
    ):
        from .notices import reminder_events

        events = list(reminder_events(lease, today))
        if events:
            overdue = any("Already paid?" in message for _, message in events)
            item.status = "UNKNOWN"
            try:
                result = twilio(
                    body=urlencode(
                        {
                            "From": settings.TWILIO_FROM,
                            "To": item.phone,
                            "Body": "Rent still shows overdue. Already paid? Report the payment in your portal or contact management. Check before paying again. Opt out in portal."
                            if overdue else "Rent reminder. Please check your rental portal for payment dates and your latest statement. You can turn off SMS in the portal.",
                        }
                    )
                )
                sid = result.get("sid")
                if isinstance(sid, str) and re.fullmatch(r"SM[0-9a-fA-F]{32}", sid):
                    item.sid = sid
                    item.status = "ACCEPTED"
            except ConnectionError:
                pass
    item.save()


@shared_task
def deliver_reminders():
    now = timezone.localtime()
    if not enabled() or not 8 <= now.hour < 19:
        return
    today = now.date()
    ReminderSMS.objects.filter(
        status="SENDING", updated_at__lt=now - timedelta(minutes=10)
    ).update(status="UNKNOWN")
    ReminderSMS.objects.filter(status="QUEUED", day__lt=today).update(
        status="SUPPRESSED"
    )
    for item in ReminderSMS.objects.filter(
        status="ACCEPTED", day__gte=today - timedelta(days=2)
    ):
        try:
            response = twilio(item.sid)
        except ConnectionError:
            continue
        if response.get("sid") == item.sid and response.get("status") in (
            "delivered",
            "failed",
            "undelivered",
            "canceled",
        ):
            item.status = response["status"].upper()
            item.save()
    for pk in ReminderSMS.objects.filter(day=today, status="QUEUED").values_list(
        "pk", flat=True
    ):
        dispatch(pk, today)
