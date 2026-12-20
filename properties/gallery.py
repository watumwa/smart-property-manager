from io import BytesIO

from PIL import Image
from django import forms
from django.contrib import messages
from django.utils import timezone
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from core.access import is_manager, visible_properties
from movein.inspections import jpeg
from tenants.workflow import audit
from .models import PortfolioPhoto, Unit


def uploads(request):
    files = request.FILES.getlist("pictures") + request.FILES.getlist("camera")
    if len(files) > 8:
        raise ValueError("Choose up to eight photos at a time.")
    if not files:
        return []
    category = request.POST.get("category", "general")
    if category not in dict(PortfolioPhoto.CATEGORIES):
        raise ValueError("Select a photo category.")
    batch = []
    for upload in files:
        try:
            data = jpeg(upload)
            with Image.open(BytesIO(data)) as image:
                image.thumbnail((480, 480))
                thumb = BytesIO()
                image.save(thumb, "JPEG", quality=78)
        except (ValueError, OSError, SyntaxError, OverflowError) as exc:
            raise ValueError("Use valid JPEG, PNG or WebP photos up to 5 MB and 24 megapixels each.") from exc
        batch.append(dict(jpeg=data, thumbnail=thumb.getvalue(), category=category))
    return batch


def add_photos(owner, batch, user):
    if not batch:
        return
    first = not owner.photos.exists()
    for index, data in enumerate(batch):
        photo = owner.photos.create(**data, uploaded_by=user, cover=first and not index)
        audit(user, owner, "PHOTO_ADDED", photo_id=photo.pk)


def available(unit):
    return (unit.property.status == "ACTIVE" and unit.status == "VACANT"
            and not unit.tenancies.filter(status__in=["ACTIVE", "PENDING"]).exists())


@login_required
@never_cache
@require_GET
def image(request, pk, size):
    sites = visible_properties(request.user)
    field = {"full": "jpeg", "thumb": "thumbnail"}.get(size)
    if not field:
        raise Http404
    photo = get_object_or_404(
        PortfolioPhoto.objects.filter(Q(building__in=sites) | Q(unit__property__in=sites)).only(field),
        pk=pk,
    )
    return HttpResponse(bytes(getattr(photo, field)), content_type="image/jpeg")


def change(request, owner):
    action = request.POST.get("action")
    if action == "upload":
        batch = uploads(request)
        if not batch:
            raise ValueError("Choose at least one photo.")
        add_photos(owner, batch, request.user)
        return
    key = request.POST.get("photo", "")
    if not key.isascii() or not key.isdigit() or len(key) > 18:
        raise Http404
    photo = get_object_or_404(owner.photos.select_for_update(), pk=key)
    if request.POST.get("version") != photo.updated_at.isoformat():
        raise ValueError("This photo changed. Review the latest version first.")
    if action == "cover":
        owner.photos.filter(cover=True).update(cover=False, updated_at=timezone.now())
        photo.cover = True
    elif action == "approve":
        photo.approved = True
    elif action == "private":
        photo.approved = False
    elif action == "category":
        photo.category = request.POST.get("category")
        if photo.category not in dict(PortfolioPhoto.CATEGORIES):
            raise ValueError("Choose a valid category.")
    elif action == "replace":
        batch = uploads(request)
        if len(batch) != 1:
            raise ValueError("Select one replacement photo.")
        photo.jpeg = batch[0]["jpeg"]
        photo.thumbnail = batch[0]["thumbnail"]
        photo.uploaded_by = request.user
        photo.created_at = timezone.now()
        photo.approved = False
    elif action == "delete" and request.POST.get("confirm") == "yes":
        photo.delete()
        if photo.cover:
            successor = owner.photos.first()
            if successor:
                successor.cover = True
                successor.save(update_fields=["cover", "updated_at"])
    else:
        raise ValueError("Confirm the action and try again.")
    if photo.pk:
        photo.save()
    audit(request.user, owner, "PHOTO_" + action.upper(), photo_id=key)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def gallery(request, kind, pk):
    sites = visible_properties(request.user)
    if kind == "unit":
        owners = Unit.objects.filter(property__in=sites)
    elif kind == "property":
        owners = sites
    else:
        raise Http404
    manager = is_manager(request.user)
    if request.method == "POST":
        if not manager:
            raise PermissionDenied
        try:
            with transaction.atomic():
                owner = get_object_or_404(owners.select_for_update(), pk=pk)
                change(request, owner)
        except ValueError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Gallery updated.")
        return redirect("portfolio-gallery", kind=kind, pk=pk)
    owner = get_object_or_404(owners, pk=pk)
    return render(request, "properties/gallery.html", dict(
        owner=owner, kind=kind, manager=manager,
        photos=owner.photos.defer("jpeg", "thumbnail").select_related("uploaded_by"),
        categories=PortfolioPhoto.CATEGORIES,
        can_list=manager and kind == "unit" and available(owner),
    ))


class ListingForm(forms.Form):
    location = forms.CharField(max_length=120, label="Public location")
    amenities = forms.CharField(max_length=240, required=False, widget=forms.Textarea(attrs={"rows": 2}))
    contact = forms.CharField(max_length=80, label="Public contact")
    selected = forms.ModelMultipleChoiceField(
        queryset=PortfolioPhoto.objects.none(), required=False, widget=forms.CheckboxSelectMultiple
    )

    def clean_selected(self):
        photos = self.cleaned_data["selected"]
        if len(photos) > 6:
            raise forms.ValidationError("Select up to six photographs.")
        return photos


def flyer(unit, lines, photos):
    from xml.sax.saxutils import escape
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Image as Picture, Table, TableStyle

    result = BytesIO()
    doc = SimpleDocTemplate(result, pagesize=A4, title="Rental vacancy", author="",
                            leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
    body = []
    for line, size, color in zip(lines, [23, 15, 19, 13, 15],
                                 ["#142E4C", "#415877", "#1754A0", "#243E58", "#142E4C"]):
        if line:
            style = ParagraphStyle("Listing", fontName="Helvetica-Bold" if size >= 15 else "Helvetica",
                                   fontSize=size, leading=size+5, spaceAfter=10, textColor=color)
            body.append(Paragraph(escape(line), style))
    images = []
    for photo in photos:
        picture = Picture(BytesIO(bytes(photo.jpeg)))
        picture._restrictSize(242, 154)
        images.append(picture)
    if images:
        if len(images) % 2:
            images.append("")
        table = Table([images[i:i+2] for i in range(0, len(images), 2)], colWidths=[252, 252])
        table.setStyle(TableStyle([
            ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EFF5FC")),
        ]))
        body.append(table)
    doc.build(body)
    response = HttpResponse(result.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="vacancy-{unit.pk}.pdf"'
    return response


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def vacancy(request, pk):
    if not is_manager(request.user):
        raise PermissionDenied
    unit = get_object_or_404(Unit.objects.select_related("property"), pk=pk)
    if not available(unit):
        raise Http404
    photos = PortfolioPhoto.objects.filter(
        Q(unit=unit) | Q(building=unit.property), approved=True
    ).defer("jpeg", "thumbnail")
    form = ListingForm(request.POST if request.method == "POST" else None)
    form.fields["selected"].queryset = photos
    lines = None
    if form.is_valid():
        data = form.cleaned_data
        photos = data["selected"]
        lines = [
            f"{unit.property.name} — Unit {unit.unit_number} to let",
            data["location"], f"UGX {unit.monthly_rent:,.0f} per month",
            data["amenities"], f"Contact {data['contact']}",
        ]
        if request.POST.get("action") == "pdf":
            # Read the approved image bytes in the same query that checks their scope.
            approved = list(photos.defer(None).defer("thumbnail"))
            if len(approved) != len(photos):
                raise Http404
            response = flyer(unit, lines, approved)
            audit(request.user, unit, "VACANCY_PDF", photos=[p.pk for p in approved])
            return response
    return render(request, "properties/vacancy.html", dict(
        unit=unit, photos=photos, form=form, lines=lines,
        share_text="\n".join(filter(bool, lines or [])),
    ))
