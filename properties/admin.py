from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import Landlord, Property, PropertyAssignment, Unit

admin.site.register(Landlord, ModelAdmin)


@admin.register(Property)
class PropertyAdmin(ModelAdmin):
    list_display = ("name", "landlord", "address", "status")
    list_filter = ("status",)

    def get_readonly_fields(self, request, obj=None):
        return (
            ("landlord",)
            if obj and (obj.units.exists() or obj.commission_terms.exists())
            else ()
        )


@admin.register(Unit)
class UnitAdmin(ModelAdmin):
    list_display = ("unit_number", "property", "monthly_rent", "status")
    list_filter = ("status", "property")

    def get_readonly_fields(self, request, obj=None):
        return ("property",) if obj else ()


admin.site.register(PropertyAssignment, ModelAdmin)
