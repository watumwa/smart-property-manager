from datetime import date
from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from django.http import FileResponse, Http404
from django.utils import timezone

from .reports import CURRENT

NAVY = "142D50"
BLUE = "235687"


def display(v):
    if isinstance(v, Decimal):
        return f"{v:,.2f}" if v % 1 else f"{v:,.0f}"
    if isinstance(v, date):
        return v.strftime("%d %b %Y")
    return str(v)


def excel(stream, reports, caption, stamp):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    for report in reports:
        ws = wb.create_sheet(report.title)
        ws.sheet_view.showGridLines = False
        ws.freeze_panes = "B6"
        ws.print_title_rows = "1:5"
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        n = len(report.columns)

        def cell(i, j, value, fill, bold=False, white=False):
            c = ws.cell(i, j)
            if isinstance(value, str):
                c.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                c.data_type = "s"
            else:
                c.value = value
            c.font = Font(
                name="Calibri",
                size=15 if i == 1 else 11,
                bold=bold,
                color="FFFFFF" if white else NAVY,
            )
            c.fill = PatternFill("solid", fgColor=fill)
            c.alignment = Alignment(
                vertical="center",
                wrap_text=True,
                horizontal="right" if isinstance(value, (int, Decimal)) else "left",
            )
            if isinstance(value, Decimal):
                c.number_format = "#,##0.00;[Red](#,##0.00);0.00"
            if isinstance(value, date):
                c.number_format = "dd mmm yyyy"

        for i, value in enumerate(
            [
                report.title,
                caption(report),
                report.note,
                "Smart Property Manager   /   UGX   /   Generated " + stamp,
            ],
            1,
        ):
            ws.merge_cells(start_row=i, end_row=i, start_column=1, end_column=n)
            cell(i, 1, value, NAVY if i == 1 else "E9F1FB", i == 1, i == 1)
            ws.row_dimensions[i].height = 36 if i != 2 else 48
        for j, name in enumerate(report.columns, 1):
            cell(5, j, name, BLUE, True, True)
            ws.column_dimensions[get_column_letter(j)].width = max(
                19,
                min(
                    42,
                    max(
                        [len(name) + 6]
                        + [len(display(r[j - 1])) + 4 for r in report.rows]
                    ),
                ),
            )
        ws.row_dimensions[5].height = 26
        for i, row in enumerate(report.rows, 6):
            for j, value in enumerate(row, 1):
                cell(i, j, value, "F3F7FC" if i % 2 else "FFFFFF")
            ws.row_dimensions[i].height = max(
                24, 17 * max(1 + len(display(v)) // 34 for v in row)
            )
        end = 5 + len(report.rows)
        ws.auto_filter.ref = f"A5:{get_column_letter(n)}{end}"
        if report.rows:
            for j, v in enumerate(report.footer, 1):
                cell(end + 1, j, v, "D8E8F9", True)
        else:
            cell(6, 1, "No records", "F3F7FC")
        ws.row_dimensions[end + 1].height = 26
    wb.save(stream)


def pdf(stream, report, caption, stamp):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, TableStyle

    width, height = landscape(A4)
    doc = SimpleDocTemplate(
        stream,
        pagesize=(width, height),
        leftMargin=30,
        rightMargin=30,
        topMargin=146,
        bottomMargin=41,
        title=report.title,
    )

    def para(value, bold=False, white=False, size=9):
        style = ParagraphStyle(
            "entry",
            fontName="Helvetica-Bold" if bold else "Helvetica",
            fontSize=size,
            leading=size + 2,
            textColor=colors.white if white else colors.HexColor("#" + NAVY),
            alignment=2 if isinstance(value, (int, Decimal)) else 0,
        )
        return Paragraph(escape(display(value)), style)

    def page(canvas, doc):
        canvas.setFillColor(colors.HexColor("#" + NAVY))
        canvas.rect(0, height - 73, width, 73, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 9)
        canvas.drawString(36, height - 25, "SMART PROPERTY MANAGER    /    UGX")
        canvas.setFont("Helvetica-Bold", 20)
        canvas.drawString(36, height - 54, report.title)
        y = height - 82
        for line, strong in [(caption(report), True), (report.note, False)]:
            p = para(line, strong)
            _, h = p.wrap(width - 72, 70)
            p.drawOn(canvas, 36, y - h)
            y -= h + 4
        canvas.setFillColor(colors.HexColor("#" + NAVY))
        canvas.setFont("Helvetica", 9)
        canvas.drawString(36, 20, "Generated " + stamp)
        canvas.drawRightString(width - 36, 20, f"Page {doc.page}")

    data = [[para(x, True, True) for x in report.columns]]
    for row in report.rows:
        data.append([para(v) for v in row])
    if report.rows:
        data.append([para(v, True) for v in report.footer])
    else:
        data.append([para("No matching records")] + [""] * (len(report.columns) - 1))
    weights = [
        1.45
        if h in ("Property", "Tenant", "Reference", "Landlord", "Category")
        else 0.68
        if h in ("Unit", "Days", "Band")
        else 1.1
        for h in report.columns
    ]
    grid = LongTable(
        data, colWidths=[(width - 72) * w / sum(weights) for w in weights], repeatRows=1
    )
    grid.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), "#" + BLUE),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), ["#FFFFFF", "#EFF4FA"]),
                ("BACKGROUND", (0, -1), (-1, -1), "#DAE9F9"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
            + ([("SPAN", (0, 1), (-1, 1))] if not report.rows else [])
        )
    )
    doc.build([grid], onFirstPage=page, onLaterPages=page)


def download(fmt, books, selection, scope, dates, stamp):
    def caption(report):
        return (
            scope
            + "    /    "
            + ("Current balances and status" if report.key in CURRENT else dates)
        )

    stream = BytesIO()
    name = selection.key
    if fmt == "pdf":
        pdf(stream, selection, caption, stamp)
        mime = "application/pdf"
    elif fmt in ("xlsx", "workbook"):
        if fmt == "workbook":
            name = "portfolio-reports"
        excel(
            stream, books.values() if fmt == "workbook" else [selection], caption, stamp
        )
        fmt = "xlsx"
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        raise Http404
    stream.seek(0)
    return FileResponse(
        stream,
        as_attachment=True,
        filename=f"{name}-{timezone.localdate()}.{fmt}",
        content_type=mime,
    )
