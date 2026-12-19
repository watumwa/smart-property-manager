from django.contrib import admin

from core.admin import LedgerAdmin

from .models import LateFeeAssessment, ManagementFee, RentCharge


@admin.register(RentCharge)
class RentChargeAdmin(LedgerAdmin):
    list_display = (
        "tenancy",
        "billing_month",
        "amount",
        "due_date",
        "status",
    )
    list_filter = ("status", "billing_month", "penalties_enabled_snapshot")


@admin.register(LateFeeAssessment)
class LateFeeAssessmentAdmin(LedgerAdmin):
    list_display = ("rent_charge", "assessment_date", "amount", "status")
    list_filter = ("status", "assessment_date")
    readonly_fields = (
        "rent_charge",
        "assessment_date",
        "amount",
        "assessed_automatically",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(ManagementFee, LedgerAdmin)
