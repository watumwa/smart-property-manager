from celery import shared_task
from .services import assess_late_fees, generate_monthly_charges

@shared_task
def generate_current_month_rent():
    return len(generate_monthly_charges())


@shared_task
def assess_current_late_fees():
    return len(assess_late_fees())
