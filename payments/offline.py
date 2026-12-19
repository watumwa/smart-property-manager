from uuid import UUID
from django.http import JsonResponse
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.db import transaction, IntegrityError
from core.access import visible_properties
from .forms import CashPaymentForm
from .models import CashSubmission
from .services import record_cash_payment

@login_required
@require_POST
def sync_cash(request):
    if not getattr(request,"collector",False) or getattr(request,"portal",None):
        return JsonResponse({"error":"Collector account required."},status=403)
    if request.POST.get("owner") != str(request.user.pk):
        return JsonResponse({"error":"Sign in as the original collector."},status=403)
    try:
        key = UUID(request.POST.get("submission",""))
    except ValueError:
        return JsonResponse({"error":"Invalid submission identifier."},status=400)
    form = CashPaymentForm(request.POST,properties=visible_properties(request.user))
    if not form.is_valid():
        return JsonResponse({"error":"Collection needs review.","fields":form.errors.get_json_data()},status=400)
    data = form.cleaned_data
    def existing():
        item = CashSubmission.objects.select_related("payment").filter(key=key).first()
        if not item:
            return None
        p = item.payment
        if p.recorded_by_id != request.user.pk or p.tenancy_id != data["tenancy"].pk or p.amount != data["amount"] or p.payment_date != data["payment_date"] or p.method != "CASH":
            return JsonResponse({"error":"Submission conflicts with an existing receipt."},status=409)
        return JsonResponse({"receipt":p.receipt_number,"submission":str(key),"status":p.status})
    result = existing()
    if result is not None:
        return result
    try:
        with transaction.atomic():
            p = record_cash_payment(tenancy=data["tenancy"],amount=data["amount"],payment_date=data["payment_date"],payer_name=data["payer_name"],source_note=data["source_note"],user=request.user)
            CashSubmission.objects.create(key=key,payment=p)
    except IntegrityError:
        result = existing()
        return result if result is not None else JsonResponse({"error":"Conflict; review before retrying."},status=409)
    except ValueError as exc:
        return JsonResponse({"error":str(exc)},status=400)
    return JsonResponse({"receipt":p.receipt_number,"submission":str(key),"status":p.status},status=201)
