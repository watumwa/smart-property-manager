from django import forms
from django.utils import timezone

from movein.services import PAYABLE
from tenants.models import Tenancy


class StatementUploadForm(forms.Form):
    statement_file = forms.FileField(
        label="Normalized Equity Bank CSV",
        help_text=(
            "Required columns: reference, transaction_date, amount and narrative."
        ),
    )

    def clean_statement_file(self):
        statement_file = self.cleaned_data["statement_file"]
        if statement_file.size > 5 * 1024 * 1024:
            raise forms.ValidationError("The statement file must be 5 MB or smaller.")
        if not statement_file.name.lower().endswith(".csv"):
            raise forms.ValidationError("Upload a CSV file.")
        return statement_file


class TransactionMatchForm(forms.Form):
    tenancy = forms.ModelChoiceField(queryset=Tenancy.objects.none())

    def __init__(self, *args, properties, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tenancy"].queryset = (
            Tenancy.objects.filter(
                PAYABLE,
                unit__property__in=properties,
            )
            .select_related("tenant", "unit__property")
            .order_by("unit__property__name", "unit__unit_number")
        )

    def clean_tenancy(self):
        tenancy = self.cleaned_data["tenancy"]
        if not tenancy.payment_reference:
            raise forms.ValidationError(
                "This tenancy does not have a payment reference yet."
            )
        return tenancy


class RentChoice(forms.ModelChoiceField):
    def label_from_instance(self, lease):
        label = str(lease)
        if lease.status == "PENDING":
            label += f" · Move-in {lease.start_date:%d %b %Y}"
        return f"{label} · UGX {lease.monthly_rent:,.0f}/month"


class CashPaymentForm(forms.Form):
    tenancy = RentChoice(queryset=Tenancy.objects.none())
    amount = forms.DecimalField(
        min_value=0.01,
        max_digits=14,
        decimal_places=2,
        label="Amount received (UGX)",
    )
    payment_date = forms.DateTimeField(
        label="Date and time received",
        input_formats=["%Y-%m-%dT%H:%M"],
        widget=forms.DateTimeInput(
            format="%Y-%m-%dT%H:%M",
            attrs={"type": "datetime-local"},
        ),
    )
    payer_name = forms.CharField(max_length=160, required=False)
    source_note = forms.CharField(
        max_length=255,
        required=False,
        label="Notes",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, *args, properties, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["tenancy"].queryset = (
            Tenancy.objects.filter(
                PAYABLE,
                unit__property__in=properties,
            )
            .select_related("tenant", "unit__property")
            .order_by("unit__property__name", "unit__unit_number")
        )
        if not self.is_bound:
            self.fields["payment_date"].initial = timezone.localtime().replace(
                second=0,
                microsecond=0,
            )

    def clean_payment_date(self):
        payment_date = self.cleaned_data["payment_date"]
        if payment_date > timezone.now():
            raise forms.ValidationError("Payment date cannot be in the future.")
        return payment_date
