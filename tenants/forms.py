from django import forms

from .models import Tenant, Tenancy


class TenantForm(forms.ModelForm):
    class Meta:
        model = Tenant
        fields = [
            "full_name",
            "phone",
            "email",
            "identification_reference",
            "emergency_contact",
            "notes",
        ]


class TenancyForm(forms.ModelForm):
    due_day = forms.IntegerField(
        required=False,
        min_value=1,
        max_value=31,
        label="Monthly billing day",
        help_text="Leave blank to use the tenant's move-in day.",
    )

    class Meta:
        model = Tenancy
        fields = [
            "tenant",
            "unit",
            "start_date",
            "end_date",
            "monthly_rent",
            "deposit_amount",
            "due_day",
            "grace_days",
            "penalties_enabled",
            "daily_late_fee",
            "late_fee_cap",
            "status",
            "agreement_file",
        ]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound and not self.instance.pk:
            self.initial["due_day"] = None

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get("start_date")
        if start_date and not cleaned_data.get("due_day"):
            cleaned_data["due_day"] = start_date.day
            self.instance.due_day = start_date.day
        return cleaned_data
