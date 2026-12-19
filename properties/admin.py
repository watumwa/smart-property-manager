from django.contrib import admin

from .models import Landlord, Property, PropertyAssignment, Unit

admin.site.register(Landlord)


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ("name", "landlord", "address", "status")
    list_filter = ("status",)

    def get_readonly_fields(self, request, obj=None):
        return (
            ("landlord",)
            if obj and (obj.units.exists() or obj.commission_terms.exists())
            else ()
        )


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ("unit_number", "property", "monthly_rent", "status")
    list_filter = ("status", "property")

    def get_readonly_fields(self, request, obj=None):
        return ("property",) if obj else ()


admin.site.register(PropertyAssignment)
