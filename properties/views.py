from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from core.access import is_manager, visible_properties
from tenants.forms import TenantForm
from tenants.models import Tenant
from tenants.workflow import audit

from .forms import PropertyForm, UnitForm
from .models import Property, Unit


@login_required
def property_list(request):
    properties = (
        visible_properties(request.user)
        .select_related("landlord")
        .prefetch_related("units")
    )
    q = request.GET.get("q", "").strip()
    if q:
        properties = properties.filter(
            Q(name__icontains=q)
            | Q(address__icontains=q)
            | Q(units__unit_number__icontains=q)
        ).distinct()
    return render(
        request,
        "properties/list.html",
        dict(properties=properties, can_manage=is_manager(request.user), q=q),
    )


@login_required
@transaction.atomic
def editor(request, kind, pk=None):
    if not is_manager(request.user) and (pk or kind != "unit"):
        raise PermissionDenied
    model, form_type = {
        "property": (Property, PropertyForm),
        "unit": (Unit, UnitForm),
        "tenant": (Tenant, TenantForm),
    }[kind]
    back = "/tenants/" if kind == "tenant" else "/properties/"
    item = get_object_or_404(model.objects.select_for_update(), pk=pk) if pk else None
    form = form_type(request.POST if request.method == "POST" else None, instance=item)
    if kind == "unit":
        form.fields["property"].queryset = visible_properties(request.user).filter(
            status="ACTIVE"
        )
        if item:
            form.fields["property"].disabled = True
            form.fields["property"].queryset = visible_properties(request.user)
        if item and item.tenancies.filter(status="ACTIVE").exists():
            form.fields["status"].disabled = True
        else:
            form.fields["status"].choices = [
                c for c in Unit.STATUS if c[0] != "OCCUPIED"
            ]
        form.fields[
            "monthly_rent"
        ].help_text = "Default for new agreements. Existing rent stays unchanged."
    if (
        kind == "property"
        and item
        and (item.units.exists() or item.commission_terms.exists())
    ):
        form.fields["landlord"].disabled = True
    if form.is_valid():
        if (
            kind == "property"
            and item
            and form.cleaned_data["status"] == "INACTIVE"
            and item.units.filter(tenancies__status="ACTIVE").exists()
        ):
            form.add_error(
                "status", "End active agreements before archiving this property."
            )
        else:
            try:
                with transaction.atomic():
                    obj = form.save()
                    audit(
                        request.user,
                        obj,
                        "EDIT" if pk else "CREATE",
                        fields=form.changed_data,
                    )
                messages.success(request, f"{obj} saved.")
                return redirect(back)
            except IntegrityError:
                form.add_error(None, "This record conflicts with an existing entry.")
    return render(
        request,
        "properties/form.html",
        dict(
            title=("Edit " if pk else "Add ") + kind,
            form=form,
            cancel=back,
            subtitle=str(item) if pk else "Fields marked * are required.",
        ),
    )


@login_required
@transaction.atomic
def remove(request, kind, pk):
    if not is_manager(request.user):
        raise PermissionDenied
    model = {"property": Property, "unit": Unit, "tenant": Tenant}[kind]
    item = get_object_or_404(model.objects.select_for_update(), pk=pk)
    back = "/tenants/" if kind == "tenant" else "/properties/"
    linked = any(
        getattr(item, r.get_accessor_name()).exists()
        for r in model._meta.related_objects
        if r.one_to_many
    )
    if linked or (kind == "unit" and item.status == "OCCUPIED"):
        messages.warning(
            request,
            "Linked records must be retained. Edit contact details, mark a vacant unit inactive or close its agreement instead.",
        )
        return redirect(back)
    if request.method == "POST" and request.POST.get("confirm") == "yes":
        label = str(item)
        try:
            with transaction.atomic():
                audit(request.user, item, "DELETE_UNUSED")
                item.delete()
            messages.success(request, f"{label} deleted.")
        except IntegrityError:
            messages.warning(
                request, "This record is now linked and cannot be removed."
            )
        return redirect(back)
    return render(
        request, "properties/remove.html", dict(item=item, kind=kind, cancel=back)
    )
