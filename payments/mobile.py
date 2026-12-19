"""Only trusted provider lookups can post money. No client success endpoint."""

from django import forms
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.module_loading import import_string

from tenants.models import Tenancy
from tenants.notices import notify

from .models import CollectionAttempt, Payment
from .services import post_verified


class MobileForm(forms.ModelForm):
    amount = forms.DecimalField(min_value=1, max_digits=12, decimal_places=0)
    phone = forms.RegexField(r"^(?:\+256|0)7[0-9]{8}$", label="Mobile number")

    class Meta:
        model = CollectionAttempt
        fields = ["network", "phone", "amount"]


def available():
    return bool(
        settings.RENT_PROVIDER
        and settings.RENT_MERCHANT
        and (
            settings.RENT_PROVIDER != "payments.flutterwave.Flutterwave"
            or settings.FLW_SECRET_KEY
        )
    )


def provider():
    if not available():
        raise ValueError("No configured payment provider")
    return import_string(settings.RENT_PROVIDER)()


def start(lease, data):
    gateway = provider()
    with transaction.atomic():
        lease = Tenancy.objects.select_for_update().get(pk=lease.pk)
        from movein.services import coverage, eligible
        if lease.status == "ENDED" or not eligible(lease):
            raise ValueError("Check tenancy status")
        outstanding = sum(b.total_balance for b in lease.rent_charges.all())
        gap = coverage(lease)["rent_gap"] or 0
        if not 0 < data["amount"] <= max(outstanding, gap):
            raise ValueError("Check outstanding balance or opening rent target")
        if lease.attempts.filter(status__in=["PENDING", "REVIEW"]).exists():
            raise ValueError("Open request")
        if hasattr(gateway, "validate"):
            gateway.validate(lease, data)
        attempt = lease.attempts.create(**data)
    try:
        link = gateway.collect(attempt)
        if settings.RENT_PROVIDER == "payments.flutterwave.Flutterwave" and isinstance(
            link, str
        ):
            attempt.authorization_url = link
    except (TimeoutError, ConnectionError):
        # The provider may have received the request. Poll before retrying.
        attempt.unconfirmed = True
    return attempt


def reconcile(pk, *, review=False):
    expected = "REVIEW" if review else "PENDING"
    attempt = CollectionAttempt.objects.get(pk=pk)
    if attempt.status != expected:
        return
    result = provider().lookup(attempt)
    with transaction.atomic():
        Tenancy.objects.select_for_update().get(pk=attempt.tenancy_id)
        attempt = CollectionAttempt.objects.select_for_update().get(pk=pk)
        if attempt.status != expected:
            return
        state = result.get("status")
        if state not in ("FAILED", "EXPIRED", "SUCCESS"):
            return
        if (
            result.get("reference") != str(attempt.reference)
            or result.get("merchant") != settings.RENT_MERCHANT
        ):
            state = "REVIEW"
        elif state == "SUCCESS":
            tx = result.get("transaction_id")
            received = result.get("received_at")
            if (
                result.get("currency") != "UGX"
                or result.get("amount") != attempt.amount
                or not isinstance(tx, str)
                or not tx.strip()
                or len(tx) > 100
                or not received
                or timezone.is_naive(received)
                or received > timezone.now()
                or Payment.objects.filter(bank_reference="MOBILE-" + tx).exists()
            ):
                state = "REVIEW"
            else:
                p = Payment.objects.create(
                    tenancy=attempt.tenancy,
                    amount=attempt.amount,
                    method="MOBILE",
                    payment_date=received,
                    bank_reference="MOBILE-" + tx,
                )
                post_verified(p, None)
                attempt.payment = p
        attempt.status = state
        attempt.save()
        if state != "SUCCESS":
            notify(
                attempt.tenancy_id,
                f"mobile-{pk}",
                f"Mobile payment status · {state}. No credit posted.",
            )
