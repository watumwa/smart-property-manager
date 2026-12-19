import re
from urllib.parse import urlencode
from celery import shared_task
from django.conf import settings
from django.utils import timezone
from core.providers import uganda
from tenants.tasks import enabled, twilio
from .models import ReceiptSMS

def receipt_text(payment):
    return f"Smart Property Manager: verified payment UGX {payment.amount:,.2f}. Reference {payment.display_reference}. Received {timezone.localtime(payment.payment_date):%d %b %Y}. Check your rental statement for allocations."

@shared_task
def deliver_receipts():
    from datetime import timedelta
    ReceiptSMS.objects.filter(status="SENDING", updated_at__lt=timezone.now()-timedelta(minutes=10)).update(status="UNKNOWN")
    if not enabled():
        return
    for pk in ReceiptSMS.objects.filter(status="QUEUED").values_list("pk",flat=True)[:100]:
        if not ReceiptSMS.objects.filter(pk=pk,status="QUEUED").update(status="SENDING",updated_at=timezone.now()):
            continue
        item = ReceiptSMS.objects.select_related("payment__tenancy__tenant").get(pk=pk)
        p = item.payment
        account = getattr(p.tenancy,"portal",None)
        item.status = "SUPPRESSED"
        if p.status == "VERIFIED" and account and account.user.is_active and item.phone and item.phone == account.sms_phone == uganda(p.tenancy.tenant.phone):
            item.status = "UNKNOWN"
            try:
                result = twilio(body=urlencode({"From":settings.TWILIO_FROM,"To":item.phone,"Body":receipt_text(p)}))
                sid = result.get("sid")
                if isinstance(sid,str) and re.fullmatch(r"SM[0-9a-fA-F]{32}",sid):
                    item.sid = sid
                    item.status = "ACCEPTED"
            except ConnectionError:
                pass
        item.save()
    for item in ReceiptSMS.objects.filter(status="ACCEPTED")[:100]:
        try:
            result = twilio(item.sid)
        except ConnectionError:
            continue
        if result.get("sid")==item.sid and result.get("status") in ("delivered","failed","undelivered","canceled"):
            item.status=result["status"].upper()
            item.save()
