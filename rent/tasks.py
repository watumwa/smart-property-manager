from celery import shared_task

from .periods import recover
from .services import assess_late_fees


@shared_task
def generate_current_month_rent():
    return len(recover())


@shared_task
def assess_current_late_fees():
    recover()
    return len(assess_late_fees())
