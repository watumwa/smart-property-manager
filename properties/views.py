from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q, Prefetch, Exists, OuterRef
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render

from core.access import is_manager, visible_properties
from tenants.forms import TenantForm
from tenants.models import Tenant, Tenancy
from tenants.workflow import audit

from .forms import PropertyForm, UnitForm
from .models import Property, Unit, PortfolioPhoto
from .gallery import uploads, add_photos


@login_required
def property_list(request):
    properties = visible_properties(request.user).select_related("landlord")
    q = request.GET.get("q", "").strip()
    state = request.GET.get("state","")
    units = Unit.objects.annotate(reserved=Exists(Tenancy.objects.filter(
        unit=OuterRef("pk"), status="PENDING", move_in__isnull=False)))
    if q:
        units = units.filter(Q(property__name__icontains=q) | Q(property__address__icontains=q)
            | Q(property__landlord__full_name__icontains=q) | Q(unit_number__icontains=q))
        properties = properties.filter(Q(name__icontains=q) | Q(address__icontains=q)
            | Q(landlord__full_name__icontains=q) | Q(units__unit_number__icontains=q)).distinct()
    if state == "RESERVED":
        units = units.filter(reserved=True)
    elif state in dict(Unit.STATUS):
        units = units.filter(status=state)
        if state == "VACANT":
            units = units.filter(reserved=False)
    if state:
        properties = properties.filter(pk__in=units.values("property_id"))
    covers = PortfolioPhoto.objects.filter(cover=True).only("id", "building_id", "unit_id")
    units = units.prefetch_related(Prefetch("photos", queryset=covers, to_attr="covers"))
    properties = properties.prefetch_related(
        Prefetch("units", queryset=units),
        Prefetch("photos", queryset=covers, to_attr="covers"),
    ).order_by("name", "pk")
    page = Paginator(properties,10).get_page(request.GET.get("page"))
    grid = request.GET.get("view") == "grid"
    if grid:
        from django.db.models import Sum
        from django.utils import timezone
        from payments.models import PaymentAllocation

        today = timezone.localdate()
        unit_ids = [unit.pk for site in page for unit in site.units.all()]
        income = dict(PaymentAllocation.objects.filter(
            rent_charge__tenancy__unit_id__in=unit_ids, payment__status="VERIFIED",
            payment__payment_date__date__range=(today.replace(day=1), today),
        ).values_list("rent_charge__tenancy__unit_id").annotate(amount=Sum("allocated_amount")))
        for site in page:
            matching = list(site.units.all())
            occupied = sum(unit.status == "OCCUPIED" for unit in matching)
            site.rate = round(100 * occupied / len(matching)) if matching else 0
            site.vacant = sum(unit.status == "VACANT" and not unit.reserved for unit in matching)
            site.received = sum(income.get(unit.pk, 0) for unit in matching)
    return render(
        request,
        "properties/list.html",
        dict(grid=grid, properties=page, page=page, state=state, states=[*Unit.STATUS, ("RESERVED","Reserved")], can_manage=is_manager(request.user), q=q),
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
    gallery_enabled = kind in ("unit", "property")
    batch = []
    if gallery_enabled and form.is_valid():
        try:
            batch = uploads(request)
        except ValueError as exc:
            form.add_error(None, str(exc))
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
                    add_photos(obj, batch, request.user)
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
            categories=PortfolioPhoto.CATEGORIES if gallery_enabled else None,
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
    if kind in ("property", "unit") and item.photos.exists():
        messages.warning(request, "Remove the gallery photos before deleting this record.")
        return redirect("portfolio-gallery", kind=kind, pk=pk)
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
