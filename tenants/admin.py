from django.contrib import admin

from core.admin import LedgerAdmin

from .models import Tenancy, Tenant

admin.site.register(Tenant)


@admin.register(Tenancy)
class TenancyAdmin(LedgerAdmin):
    list_display = (
        "tenant",
        "unit",
        "payment_reference",
        "monthly_rent",
        "start_date",
        "due_day",
        "grace_days",
        "daily_late_fee",
        "status",
    )
    list_filter = ("status", "penalties_enabled")
