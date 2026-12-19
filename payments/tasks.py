import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from tenants.notices import notify

from .mobile import available, reconcile
from .models import CollectionAttempt


@shared_task
def check_mobile():
    if not available():
        return
    for pk in CollectionAttempt.objects.filter(status="PENDING").values_list(
        "pk", flat=True
    ):
        try:
            reconcile(pk)
        except Exception:
            logging.getLogger(__name__).warning("Cannot reconcile collection %s", pk)
        with transaction.atomic():
            stale = (
                CollectionAttempt.objects.select_for_update()
                .filter(
                    pk=pk,
                    status="PENDING",
                    created_at__lt=timezone.now() - timedelta(hours=24),
                )
                .first()
            )
            if stale:
                stale.status = "REVIEW"
                stale.save()
                notify(
                    stale.tenancy_id,
                    f"mobile-review-{pk}",
                    "Payment confirmation delayed. Contact your manager before trying again.",
                )

# Register receipt delivery task during Celery autodiscovery.
from .receipt_delivery import deliver_receipts
