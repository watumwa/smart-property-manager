from django import forms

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
                status="ACTIVE",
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
