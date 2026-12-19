from django.contrib import admin
from .models import Tenant,Tenancy
admin.site.register(Tenant)
@admin.register(Tenancy)
class TenancyAdmin(admin.ModelAdmin):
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
