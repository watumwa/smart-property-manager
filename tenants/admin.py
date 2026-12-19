from django.contrib import admin
from unfold.admin import ModelAdmin

from core.admin import LedgerAdmin

from .models import ReminderSMS, Tenancy, Tenant

admin.site.register(Tenant, ModelAdmin)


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


@admin.register(ReminderSMS)
class ReminderAdmin(LedgerAdmin):
    list_display = ("day", "account_id", "status", "sid")
    list_filter = ("status", "day")
