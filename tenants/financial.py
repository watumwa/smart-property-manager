from collections import defaultdict
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, Http404
from django.shortcuts import render, get_object_or_404
from django.utils import timezone
from core.access import visible_properties
from payments.models import Payment, PaymentAllocation
from rent.models import RentCharge, LateFeeAssessment
from .models import Tenant, Tenancy

ZERO = Decimal("0")

def agreements(request):
    qs = Tenancy.objects.select_related("unit__property", "tenant")
    if request.portal:
        return qs.filter(pk=request.portal.tenancy_id)
    return qs.filter(unit__property__in=visible_properties(request.user))

@login_required
def directory(request):
    qs = Tenant.objects.filter(tenancies__in=agreements(request)).distinct()
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(full_name__icontains=q)
    from django.core.paginator import Paginator
    return render(request, "tenants/financial_directory.html", {"page": Paginator(qs.order_by("full_name", "pk"), 25).get_page(request.GET.get("page")), "q": q})

@login_required
def profile(request, pk):
    scoped = agreements(request)
    tenant = get_object_or_404(Tenant.objects.filter(tenancies__in=scoped).distinct(), pk=pk)
    leases = scoped.filter(tenant=tenant)
    charges = list(RentCharge.objects.filter(tenancy__in=leases).select_related("tenancy__unit"))
    payments = list(Payment.objects.filter(tenancy__in=leases).select_related("tenancy__unit").order_by("-payment_date", "-pk"))
    fees = list(LateFeeAssessment.objects.filter(rent_charge__tenancy__in=leases, status="ACTIVE").select_related("rent_charge__tenancy__unit"))
    allocations = defaultdict(list)
    for a in PaymentAllocation.objects.filter(rent_charge__in=charges, payment__status="VERIFIED").select_related("payment"):
        allocations[a.rent_charge_id].append(a)
    monthly = defaultdict(lambda: [ZERO, ZERO])
    events = []
    ontime = late = grace = unknown = unsettled = 0
    def day(dt):
        return timezone.localtime(dt).date() if timezone.is_aware(dt) else dt.date()
    for c in charges:
        monthly[c.billing_month][0] += c.amount
        events.append((c.due_date, 0, c.pk, f"Rent · {c.tenancy.unit}", c.amount, ZERO))
        total = ZERO
        settled = None
        undated = False
        for a in sorted(allocations[c.pk], key=lambda a: (a.payment.payment_date is None, a.payment.payment_date or a.payment.created_at, a.pk)):
            total += a.allocated_amount
            if not a.payment.payment_date:
                undated = True
            if total >= c.amount:
                settled = day(a.payment.payment_date) if a.payment.payment_date else None
                break
        monthly[c.billing_month][1] += sum((a.allocated_amount for a in allocations[c.pk]), ZERO)
        if c.amount == 0:
            continue
        if total < c.amount:
            unsettled += 1
        elif undated or settled is None:
            unknown += 1
        elif settled <= c.due_date:
            ontime += 1
        elif settled <= c.grace_deadline:
            grace += 1
        else:
            late += 1
    for f in fees:
        events.append((f.assessment_date, 1, f.pk, f"Penalty · {f.rent_charge.tenancy.unit}", f.amount, ZERO))
    for p in payments:
        if p.status == "VERIFIED":
            events.append((day(p.payment_date or p.created_at), 2, p.pk, f"Payment · {p.display_reference}", ZERO, p.amount))
    from movein.models import Settlement
    for item in Settlement.objects.filter(tenancy__in=leases).select_related("payment"):
        if item.kind == "RENT_REFUND":
            events.append((day(item.created_at), 3, item.pk, f"Rent refund · {item.reference}", item.amount, ZERO))
    balance = ZERO
    ledger = []
    for d, kind, key, description, debit, credit in sorted(events):
        balance += debit - credit
        ledger.append((d, description, debit, credit, balance))
    scale = max([v for pair in monthly.values() for v in pair] + [Decimal("1")])
    months = [(m, billed, paid, int(billed*100/scale), int(paid*100/scale)) for m,(billed,paid) in sorted(monthly.items())]
    ctx = dict(tenant=tenant, leases=leases, charges=charges, payments=payments, ledger=ledger, months=months, ontime=ontime, grace=grace, late=late, unknown=unknown, unsettled=unsettled, balance=balance, rent_total=sum((c.amount for c in charges), ZERO), fee_total=sum((f.amount for f in fees), ZERO), paid_total=sum((p.amount for p in payments if p.status=="VERIFIED"), ZERO))
    export = request.GET.get("export")
    if export in ("pdf", "xlsx"):
        return download(ctx, export)
    return render(request, "tenants/financial_profile.html", ctx)

def download(ctx, export):
    rows = [("Date", "Description", "Debit UGX", "Credit UGX", "Balance UGX")] + ctx["ledger"]
    stream = BytesIO()
    if export == "xlsx":
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        from openpyxl.utils import get_column_letter
        wb = Workbook()
        ws = wb.active
        ws.title = "Net ledger"
        def add(sheet, data):
            for row in data:
                sheet.append(list(row))
                for cell in sheet[sheet.max_row]:
                    if isinstance(cell.value, str):
                        cell.data_type = "s"
                    elif isinstance(cell.value, Decimal):
                        cell.number_format = '#,##0.00'
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="34495B")
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for i in range(1, sheet.max_column+1):
                sheet.column_dimensions[get_column_letter(i)].width = 42 if i == 2 else 22
        add(ws, rows)
        add(wb.create_sheet("Monthly rent"), [("Month","Billed UGX","Allocated rent UGX")] + [r[:3] for r in ctx["months"]])
        add(wb.create_sheet("Payments"), [("Date","Reference","Method","Amount UGX","Status")] + [(p.payment_date.isoformat() if p.payment_date else "",p.display_reference,p.get_method_display(),p.amount,p.get_status_display()) for p in ctx["payments"]])
        wb.save(stream)
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, LongTable, TableStyle
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        styles = getSampleStyleSheet()
        doc = SimpleDocTemplate(stream, pagesize=A4, leftMargin=32, rightMargin=32)
        data = [[Paragraph(escape(str(v)), styles["BodyText"]) if i==1 else (f"{v:,.2f}" if isinstance(v,Decimal) else str(v)) for i,v in enumerate(row)] for row in rows]
        table = LongTable(data, repeatRows=1, colWidths=[72,190,85,85,85])
        table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#e2eae7")),("VALIGN",(0,0),(-1,-1),"TOP"),("FONTSIZE",(0,0),(-1,-1),8),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f4f6f5")]),("ALIGN",(2,1),(-1,-1),"RIGHT")]))
        doc.build([Paragraph("Tenant financial statement",styles["Title"]),Paragraph(escape(ctx["tenant"].full_name),styles["Heading2"]),Paragraph("Current net ledger across accessible agreements. Excludes reversed payments and inactive penalties; not a historical audit ledger.",styles["BodyText"]),Spacer(1,12),table,Spacer(1,12),Paragraph(f"Net balance: UGX {ctx['balance']:,.2f}",styles["Heading2"])])
        mime = "application/pdf"
    response = HttpResponse(stream.getvalue(), content_type=mime)
    response["Content-Disposition"] = f'attachment; filename="tenant-financial-{ctx["tenant"].pk}.{export}"'
    response["Cache-Control"] = "no-store"
    return response
