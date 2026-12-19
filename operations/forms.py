from django import forms
from django.contrib.auth.models import User
from django.utils import timezone

from core.access import visible_properties
from properties.models import Property, Unit
from tenants.models import Tenancy

from .models import Expense, MaintenanceRequest, UtilityBill


class ScopedForm(forms.ModelForm):
    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        sites = visible_properties(user)
        self.fields["property"].queryset = sites
        if self.instance.pk:
            self.fields["property"].disabled = True
        if "unit" in self.fields:
            self.fields["unit"].queryset = Unit.objects.filter(
                property__in=sites
            ).select_related("property")
        for name, field in self.fields.items():
            if isinstance(field, forms.DateField):
                field.widget = forms.DateInput(
                    format="%Y-%m-%d", attrs={"type": "date"}
                )
            if isinstance(field, forms.DecimalField):
                field.label += " (UGX)"
                field.widget.attrs.update(min=1 if name == "amount" else 0, step=1)

    def clean(self):
        d = super().clean()
        unit = d.get("unit")
        if unit and unit.property != d.get("property"):
            self.add_error("unit", "Choose a unit at this property.")
        for key in ("estimated_cost", "actual_cost", "amount"):
            value = d.get(key)
            if value is not None and (
                value < 0 or value % 1 or key == "amount" and not value
            ):
                self.add_error(
                    key, "Enter whole shillings. Bills and expenses must be positive."
                )
        return d


class BillForm(ScopedForm):
    class Meta:
        model = UtilityBill
        fields = [
            "property",
            "unit",
            "payer",
            "tenancy",
            "utility_type",
            "account_or_meter_number",
            "billing_period",
            "due_date",
            "amount",
        ]
        help_texts = {
            "billing_period": "Choose a service date within the billing month.",
            "tenancy": "Required only when a tenant pays. Select the agreement for this unit.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tenancy"].queryset = Tenancy.objects.filter(
            unit__property__in=self.fields["property"].queryset
        ).select_related("tenant", "unit__property")
        if self.instance.pk:
            for key in ("payer", "unit", "tenancy"):
                self.fields[key].disabled = True

    def clean(self):
        d = super().clean()
        lease = d.get("tenancy")
        day = d.get("billing_period")
        if d.get("payer") == "TENANT":
            if (
                not lease
                or lease.status == "PENDING"
                or lease.unit != d.get("unit")
                or not day
                or not lease.start_date
                or day < lease.start_date
                or (lease.end_date and day > lease.end_date)
            ):
                self.add_error(
                    "tenancy", "Choose the tenant and unit covered on the service date."
                )
        elif lease:
            self.add_error("tenancy", "Clear the agreement for a non-tenant bill.")
        if day and d.get("due_date") and d["due_date"] < day:
            self.add_error("due_date", "Payment cannot be due before service.")
        if not self.errors:
            # Serialize duplicate checks for concurrent submissions at one property.
            Property.objects.select_for_update().get(pk=d["property"].pk)
        if (
            not self.errors
            and UtilityBill.objects.filter(
                property=d["property"],
                unit=d["unit"],
                tenancy=lease,
                utility_type=d["utility_type"],
                account_or_meter_number=d["account_or_meter_number"],
                billing_period__year=day.year,
                billing_period__month=day.month,
            )
            .exclude(pk=self.instance.pk)
            .exclude(status="CANCELLED")
            .exists()
        ):
            raise forms.ValidationError(
                "This account already has a bill for that month. Check the register."
            )
        return d


class RepairForm(ScopedForm):
    class Meta:
        model = MaintenanceRequest
        fields = [
            "property",
            "unit",
            "reported_by",
            "priority",
            "description",
            "assigned_to",
            "estimated_cost",
            "actual_cost",
        ]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}
        help_texts = {
            "actual_cost": "Enter 0 for a free repair. Set the final amount before closing."
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["assigned_to"].queryset = (
            User.objects.filter(
                is_active=True,
                property_assignments__property__in=self.fields["property"].queryset,
                rental_account__isnull=True,
            )
            .exclude(staff_profile__is_active=False)
            .distinct()
        )
        if self.instance.tenancy_id:
            for name in ("unit", "reported_by", "description"):
                self.fields[name].disabled = True

    def clean(self):
        d = super().clean()
        staff = d.get("assigned_to")
        if (
            staff
            and not visible_properties(staff)
            .filter(pk=getattr(d.get("property"), "pk", None))
            .exists()
        ):
            self.add_error("assigned_to", "Choose staff assigned to this property.")
        return d


class ExpenseForm(ScopedForm):
    class Meta:
        model = Expense
        fields = ["property", "incurred_on", "category", "amount", "description"]
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}
        help_texts = {
            "category": "For example, cleaning or security. Submit repairs and bills from their registers."
        }

    def clean_incurred_on(self):
        day = self.cleaned_data["incurred_on"]
        if day > timezone.localdate():
            raise forms.ValidationError("Choose today or an earlier date.")
        return day
