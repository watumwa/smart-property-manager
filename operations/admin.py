from django.contrib import admin

from core.admin import LedgerAdmin

from .models import (
    AuditLog,
    CommissionTerm,
    Expense,
    LandlordPayout,
    MaintenanceRequest,
    UtilityBill,
)

admin.site.register(UtilityBill, LedgerAdmin)
admin.site.register(MaintenanceRequest, LedgerAdmin)
admin.site.register(Expense, LedgerAdmin)


@admin.register(AuditLog)
class AuditLogAdmin(LedgerAdmin):
    list_display = ("created_at", "user", "action", "model_name", "record_id")
    readonly_fields = (
        "created_at",
        "updated_at",
        "user",
        "action",
        "model_name",
        "record_id",
        "details",
        "ip_address",
    )


admin.site.register(CommissionTerm, LedgerAdmin)
admin.site.register(LandlordPayout, LedgerAdmin)
