from django.contrib import admin

from .models import Acknowledgement


@admin.register(Acknowledgement)
class AcknowledgementAdmin(admin.ModelAdmin):
    list_display = ("user", "category", "object_id", "priority", "version", "acknowledged_at")
    list_filter = ("category", "priority", "acknowledged_at")
    search_fields = ("user__username", "=object_id")
    list_select_related = ("user",)

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
