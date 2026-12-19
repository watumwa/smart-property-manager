import logging

from celery import shared_task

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
            logging.getLogger(__name__).exception("Cannot reconcile collection %s", pk)
