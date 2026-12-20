"""Agreement-scoped condition reports and security deposit clearance."""

from decimal import Decimal
from io import BytesIO
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods
from PIL import Image, ImageOps

from core.access import is_manager, visible_properties
from tenants.models import Tenancy
from tenants.notices import notify
from tenants.workflow import adjust, audit, deposit, held
from .models import Inspection, InspectionPhoto, VacateNotice
from .readiness import inspections_ready

AREAS = (
    "Doors and locks",
    "Windows",
    "Walls and ceilings",
    "Floors",
    "Plumbing",
    "Electrical fittings",
    "Furniture and other items",
)
CONDITIONS = ("Good", "Worn", "Damaged", "Missing", "Not applicable")


def jpeg(upload):
    if upload.size > 5 * 1024 * 1024:
        raise ValueError("Choose a photo no larger than 5 MB.")
    try:
        with Image.open(upload, formats=["JPEG", "PNG", "WEBP"]) as image:
            if image.width * image.height > 24000000:
                raise ValueError("Use an image of 24 megapixels or less.")
            image.thumbnail((1440, 1440))
            clean = ImageOps.exif_transpose(image).convert("RGB")
            result = BytesIO()
            clean.save(result, "JPEG", quality=82)
            return result.getvalue()
    except (OSError, Image.DecompressionBombError, SyntaxError) as exc:
        raise ValueError("Use a valid JPEG, PNG or WebP photograph.") from exc


class ReportForm(forms.Form):
    inspected_on = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}), initial=timezone.localdate
    )
    notes = forms.CharField(
        required=False, max_length=600, widget=forms.Textarea(attrs={"rows": 2})
    )

    def __init__(self, stage, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stage = stage
        self.groups = []
        for i, area in enumerate(AREAS):
            fields = {
                "condition": forms.ChoiceField(
                    choices=[("", "Select condition")] + [(c, c) for c in CONDITIONS],
                    label="Condition",
                ),
                "detail": forms.CharField(label="Observations", required=False, max_length=250),
                "photo": forms.FileField(
                    label="Photo",
                    required=False,
                    widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
                ),
            }
            if stage == "OUT":
                fields["cost"] = forms.DecimalField(
                    label="Tenant repair cost (UGX)",
                    required=False,
                    min_value=0,
                    max_digits=14,
                    decimal_places=2,
                )
            names = []
            for key, field in fields.items():
                name = f"{key}_{i}"
                self.fields[name] = field
                names.append(name)
            self.groups.append((area, [self[k] for k in names]))

    def clean(self):
        data = super().clean()
        self.rows = []
        self.pictures = {}
        if data.get("inspected_on") and data["inspected_on"] > timezone.localdate():
            self.add_error("inspected_on", "Inspection date cannot be in the future.")
        for i, area in enumerate(AREAS):
            condition = data.get(f"condition_{i}")
            detail = data.get(f"detail_{i}", "")
            cost = data.get(f"cost_{i}") or Decimal(0)
            if cost and (condition not in ("Damaged", "Missing") or not detail):
                self.add_error(
                    f"cost_{i}", "Describe the missing item or damage before charging for it."
                )
            if upload := data.get(f"photo_{i}"):
                try:
                    self.pictures[area] = jpeg(upload)
                except ValueError as exc:
                    self.add_error(f"photo_{i}", str(exc))
            self.rows.append(dict(area=area, condition=condition, detail=detail, cost=str(cost)))
        return data


def scope(request):
    if request.portal:
        return Tenancy.objects.filter(pk=request.portal.tenancy_id)
    return Tenancy.objects.filter(unit__property__in=visible_properties(request.user))


@login_required
@require_GET
@never_cache
def register(request):
    if not inspections_ready():
        return HttpResponse(
            "Inspections are waiting for the movein database migration.", status=503
        )
    q = request.GET.get("q", "").strip()
    state = request.GET.get("state", "")
    qs = (
        scope(request)
        .select_related("tenant", "unit__property")
        .annotate(
            leaving=Exists(VacateNotice.objects.filter(tenancy=OuterRef("pk"), withdrawn=False)),
            baseline=Exists(
                Inspection.objects.filter(tenancy=OuterRef("pk"), stage="IN", superseded=False)
            ),
            cleared=Exists(
                Inspection.objects.filter(tenancy=OuterRef("pk"), closed_at__isnull=False)
            ),
        )
        .filter(Q(status__in=["ACTIVE", "PENDING"]) | Q(cleared=True) | Q(baseline=True))
    )
    if q:
        qs = qs.filter(
            Q(tenant__full_name__icontains=q)
            | Q(unit__unit_number__icontains=q)
            | Q(unit__property__name__icontains=q)
        )
    if state == "leaving":
        qs = qs.filter(leaving=True, status="ACTIVE")
    elif state == "in":
        qs = qs.filter(baseline=False, status__in=["PENDING", "ACTIVE"])
    elif state == "closed":
        qs = qs.filter(cleared=True)
    page = Paginator(qs.order_by("cleared", "-leaving", "tenant__full_name", "pk"), 25).get_page(
        request.GET.get("page")
    )
    return render(request, "movein/register.html", dict(page=page, q=q, state=state))


@login_required
@require_GET
@never_cache
def photo(request, pk):
    if not inspections_ready():
        return HttpResponse(
            "Inspections are waiting for the movein database migration.", status=503
        )
    item = get_object_or_404(InspectionPhoto, pk=pk, inspection__tenancy__in=scope(request))
    response = HttpResponse(bytes(item.jpeg), content_type="image/jpeg")
    response["X-Content-Type-Options"] = "nosniff"
    return response


def check(ok, message="This record has changed. Refresh the page and try again."):
    if not ok:
        raise ValueError(message)


def text(data, key, length=150):
    value = data.get(key, "").strip()
    check(
        value and len(value) <= length,
        f"Enter {key.replace('_',' ')} of up to {length} characters.",
    )
    return value


def current(lease):
    reports = {
        r.stage: r
        for r in lease.inspections.filter(superseded=False).select_related(
            "inspector", "signed_by", "approved_by"
        )
    }
    return (
        lease.vacate_notices.filter(withdrawn=False).first(),
        reports.get("IN"),
        reports.get("OUT"),
    )


def settle_report(user, lease, report, data):
    check(report.approved_at and not report.settled_at)
    check(
        held(lease) == report.deposit_balance,
        "Deposit balance changed. Review the inspection again.",
    )
    check(data.get("confirmed") == "yes", "Confirm the actual settlement before recording it.")
    remaining = report.deduction
    for i, row in enumerate(report.checklist):
        amount = min(remaining, Decimal(row["cost"]))
        if amount:
            deposit(
                user,
                lease,
                "DEDUCTION",
                amount,
                f"INS-{report.pk}-{i+1}",
                f'{row["area"]} · {row["detail"]}'[:255],
            )
            remaining -= amount
    if report.refund:
        report.refund_reference = text(data, "reference", 80)
        deposit(
            user,
            lease,
            "REFUND",
            report.refund,
            report.refund_reference,
            f"Security refund after inspection #{report.pk}",
        )
    report.settled_at = timezone.now()
    report.save()


@transaction.atomic
def process(request, pk, form):
    # Serialize with receipts, corrections and the existing end-tenancy action.
    lease = get_object_or_404(scope(request).select_for_update(), pk=pk)
    notice, opening, closing = current(lease)
    user, data = request.user, request.POST
    manager = is_manager(user) and not request.portal
    action = data.get("action")
    if request.portal and action not in ("notice", "sign"):
        raise PermissionDenied
    if action not in ("notice", "sign", "inspect") and not manager:
        raise PermissionDenied
    check(lease.status in ("ACTIVE", "PENDING"), "This agreement is closed.")
    obj = lease
    if action == "notice":
        check(lease.status == "ACTIVE" and not notice)
        date = forms.DateField().clean(data.get("intended_date"))
        check(date >= timezone.localdate(), "Choose today or a later move-out date.")
        obj = VacateNotice.objects.create(
            tenancy=lease,
            intended_date=date,
            note=data.get("note", "").strip()[:255],
            recorded_by=user,
        )
        label = f"Notice to vacate recorded for {date:%d %b %Y}."
    elif action == "withdraw":
        check(notice and not closing and data.get("notice") == str(notice.pk))
        obj = notice
        obj.withdrawn = True
        obj.save()
        label = "Notice withdrawn."
    elif action == "inspect":
        check(form and form.is_valid())
        if form.stage == "IN":
            check(not opening and not notice and not closing)
        else:
            check(
                lease.status == "ACTIVE"
                and notice
                and not closing
                and str(notice.pk) == data.get("notice")
            )
            check(
                not opening or form.cleaned_data["inspected_on"] >= opening.inspected_on,
                "Check the inspection dates.",
            )
        obj = Inspection.objects.create(
            tenancy=lease,
            stage=form.stage,
            inspector=user,
            inspected_on=form.cleaned_data["inspected_on"],
            notes=form.cleaned_data["notes"],
            checklist=form.rows,
            deposit_balance=held(lease),
        )
        for area, picture in form.pictures.items():
            obj.photos.create(area=area, jpeg=picture)
        label = f"{obj.get_stage_display()} inspection ready for signature."
    else:
        obj = next((r for r in (opening, closing) if r and str(r.pk) == data.get("report")), None)
        check(obj and not obj.closed_at)
        if action == "revise":
            check(not obj.settled_at and (obj == closing or not notice))
            obj.superseded = True
            obj.save()
            label = "Report archived. Complete a replacement and collect new signatures."
        elif action == "sign":
            if not (request.portal or manager):
                raise PermissionDenied
            check(not obj.signed_at and not obj.approved_at)
            obj.tenant_name = text(data, "tenant_name")
            check(data.get("confirmed") == "yes", "Confirm your agreement with this report.")
            if not request.portal:
                check(request.FILES.get("signed_copy"), "Attach the tenant’s signed paper report.")
                obj.photos.create(area="Signed copy", jpeg=jpeg(request.FILES["signed_copy"]))
            obj.signed_by = user
            obj.signed_at = timezone.now()
            obj.save()
            label = "Tenant signature recorded."
        elif action == "approve":
            check(obj.signed_at and not obj.approved_at and data.get("confirmed") == "yes")
            obj.representative = text(data, "representative")
            obj.approved_by = user
            obj.approved_at = timezone.now()
            obj.save()
            label = "Report approved by the landlord or authorised representative."
        elif action == "settle":
            check(obj == closing)
            settle_report(user, lease, obj, data)
            label = f"Deposit settled. Deductions UGX {obj.deduction:,.2f}. Refund UGX {obj.refund:,.2f}."
        elif action == "close":
            check(
                obj == closing
                and obj.settled_at
                and notice
                and notice.intended_date <= timezone.localdate(),
                "Complete settlement and wait until the move-out date.",
            )
            adjust(
                user,
                pk,
                dict(action="EXIT", reason=f"Inspection #{obj.pk} completed"),
                clearance=obj.pk,
            )
            obj.closed_at = timezone.now()
            obj.save()
            label = "Tenancy closed and unit released. Clearance certificate ready."
        else:
            raise PermissionDenied
    audit(user, obj, "INSPECTION_" + action.upper(), label, lease=pk)
    notify(pk, str(uuid4()), label)
    return label


@login_required
@require_http_methods(["GET", "POST"])
@never_cache
def detail(request, pk):
    if not inspections_ready():
        return HttpResponse(
            "Inspections are waiting for the movein database migration.", status=503
        )
    lease = get_object_or_404(
        scope(request).select_related("tenant", "unit__property__landlord"), pk=pk
    )
    notice, opening, closing = current(lease)
    manager = is_manager(request.user) and not request.portal
    stage = "OUT" if notice else "IN"
    form = None
    if not request.portal and lease.status != "ENDED" and not (closing if notice else opening):
        form = ReportForm(stage)
    if request.method == "POST":
        if request.POST.get("action") == "inspect":
            if request.portal:
                raise PermissionDenied
            if form and request.POST.get("stage") == stage:
                form = ReportForm(stage, request.POST, request.FILES)
            else:
                form = None
        if not form or not form.is_bound or form.is_valid():
            try:
                label = process(request, pk, form)
                messages.success(request, label)
            except IntegrityError:
                messages.error(request, "Duplicate reference or entry. No changes were saved.")
            except (ValueError, forms.ValidationError) as exc:
                messages.error(
                    request, " ".join(exc.messages) if hasattr(exc, "messages") else str(exc)
                )
            return redirect("inspection", pk=pk)
        messages.error(request, "Check the highlighted fields and reselect photos before saving.")
    reports = [r for r in (opening, closing) if r]
    rows = {}
    for report in reports:
        photos = dict(report.photos.values_list("area", "pk"))
        report.signed_copy = photos.get("Signed copy")
        for row in report.checklist:
            row["photo"] = photos.get(row["area"])
            rows.setdefault(row["area"], {})[report.stage] = row
    history = list(lease.inspections.filter(superseded=True).order_by("-pk"))
    for archived in history:
        archived.photo_links = archived.photos.defer("jpeg")
    return render(
        request,
        "movein/detail.html",
        dict(
            lease=lease,
            opening=opening,
            closing=closing,
            reports=reports,
            rows=rows,
            notice=notice,
            manager=manager,
            stage=stage,
            form=form,
            held=held(lease),
            today=timezone.localdate(),
            history=history,
        ),
    )
