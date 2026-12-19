from django.contrib import admin

from core.admin import LedgerAdmin

from .models import BankTransaction, Payment, PaymentAllocation


@admin.register(Payment)
class PaymentAdmin(LedgerAdmin):
    list_display = (
        "display_reference",
        "tenancy",
        "amount",
        "method",
        "status",
        "payment_date",
    )
    list_filter = ("status", "method")
    readonly_fields = (
        "tenancy",
        "amount",
        "method",
        "bank_reference",
        "receipt_number",
        "payer_name",
        "payment_date",
        "status",
        "recorded_by",
        "verified_at",
        "verified_by",
        "source_note",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PaymentAllocation)
class PaymentAllocationAdmin(LedgerAdmin):
    list_display = ("payment", "rent_charge", "late_fee", "allocated_amount")
    readonly_fields = (
        "payment",
        "rent_charge",
        "late_fee",
        "allocated_amount",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BankTransaction)
class BankTransactionAdmin(LedgerAdmin):
    list_display = (
        "bank_reference",
        "transaction_date",
        "amount",
        "reconciliation_status",
        "matched_payment",
    )
    readonly_fields = (
        "bank_name",
        "bank_reference",
        "transaction_date",
        "amount",
        "narrative",
        "matched_payment",
        "reconciliation_status",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
