"""Role-scoped reminders for active work items and unread tenant notices."""

from datetime import datetime, time, timedelta
from math import ceil

from django.db import connection, transaction
from django.db.models import Case, Exists, IntegerField, OuterRef, Value, When
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from core.alerts import sources

from .models import Acknowledgement

INTERVAL = 300
LIMIT = 12
LEVELS = ("Critical", "Important", "Normal", "Informational")
DEFAULTS = {
    "disputes": 0,
    "escalations": 1,
    "followup": 1,
    "variance": 0,
    "mobile": 1,
    "cash": 1,
    "payouts": 1,
    "vacating": 1,
    "payments": 2,
    "expiry": 2,
}
VERSION = {
    "variance": "received_at",
    "new": "created_at",
    "cash": "created_at",
    "payments": "created_at",
}


def ready():
    if getattr(connection, "_ack_ready", False):
        return True
    exists = Acknowledgement._meta.db_table in connection.introspection.table_names()
    if exists and not connection.in_atomic_block:
        connection._ack_ready = True
    return exists


def priority(key):
    if key == "repairs":
        return Case(
            When(priority="URGENT", then=Value(0)),
            When(priority="HIGH", then=Value(1)),
            default=Value(2),
            output_field=IntegerField(),
        )
    if key == "new":
        return Case(
            When(event__startswith="mobile-review-", then=Value(1)),
            When(event__startswith="late-", then=Value(1)),
            When(event__startswith="verified-", then=Value(3)),
            When(event__startswith="repair-", then=Value(3)),
            default=Value(2),
            output_field=IntegerField(),
        )
    return Value(DEFAULTS[key], output_field=IntegerField())


def stamp(key, row):
    return getattr(row, VERSION.get(key, "updated_at"))


def token(key, row):
    return f"{key}:{row.pk}:{stamp(key,row).isoformat()}"


def description(key, row):
    if key == "new":
        return row.message
    if key in {"disputes", "escalations", "followup"}:
        return f"{row.charge.tenancy} · Rent due {row.charge.due_date} · UGX {row.remaining:,.0f} outstanding. Check payment evidence."
    if key == "variance":
        return f"Handover #{row.pk} · {row.collector} · Expected UGX {row.expected:,.2f}, counted UGX {row.counted:,.2f}. Difference UGX {row.discrepancy:,.2f}."
    if key == "cash":
        return (
            f"Handover #{row.pk} · {row.collector} · UGX {row.declared:,.2f} awaiting confirmation."
        )
    if key == "payments":
        return f"{row.tenancy} · {row.display_reference} · UGX {row.amount:,.2f} awaiting verification."
    if key == "mobile":
        return f"{row.tenancy} · UGX {row.amount:,.2f} · Review mobile payment {row.reference}."
    if key == "payouts":
        return f"{row.landlord} · {row.property} · UGX {row.amount:,.2f} awaiting payout approval."
    if key == "repairs":
        return f"Request #{row.pk} · {row.unit or row.property} · {row.get_status_display()} · {row.description}"
    if key == "vacating":
        return f"{row.tenancy} · Notice to vacate on {row.intended_date:%d %b %Y}."
    return f"{row} · Agreement ends {row.end_date:%d %b %Y}."


def attach(request, rows):
    if not rows or not ready():
        return
    seen = {
        (r.category, r.object_id, r.version): r.acknowledged_at
        for r in Acknowledgement.objects.filter(
            user=request.user, object_id__in=[r.pk for _, r in rows]
        )
    }
    for key, row in rows:
        if key in ("closed", "read"):
            continue
        row.ack_token = token(key, row)
        row.ack_time = seen.get((key, row.pk, stamp(key, row)))


def pending(request):
    now = timezone.now()
    due = []
    next_check = 30
    for key, (title, qs, _) in sources(request).items():
        if key in ("read", "closed"):
            continue
        version = VERSION.get(key, "updated_at")
        if key != "new":
            seen = Acknowledgement.objects.filter(
                user=request.user, category=key, object_id=OuterRef("pk"), version=OuterRef(version)
            )
            qs = qs.filter(~Exists(seen))
        qs = (
            qs.annotate(importance=priority(key))
            .filter(importance__lt=3)
            .order_by("importance", version, "pk")
        )
        for row in qs[:LIMIT]:
            started = stamp(key, row)
            if key == "expiry":
                window = timezone.make_aware(
                    datetime.combine(row.end_date - timedelta(days=30), time.min)
                )
                started = max(started, window)
            delay = 0 if row.importance == 0 else INTERVAL
            remaining = ceil((started - now).total_seconds()) + delay
            if remaining > 0:
                next_check = min(next_check, remaining)
                continue
            due.append((row.importance, started, key, row, title))
    due.sort(key=lambda entry: entry[:3])
    mandatory = bool(due and due[0][0] < 2)
    items = [
        dict(
            token=token(key, row),
            priority=LEVELS[level],
            title="Tenant notice" if key == "new" else title,
            message=description(key, row),
        )
        for level, _, key, row, title in due[:LIMIT]
        if (level < 2) == mandatory
    ]
    state = dict(user=str(request.user.pk), items=items, mandatory=mandatory, next=next_check)
    if request.portal:
        state["unread"] = request.user.rental_notices.filter(read_at=None).count()
    return JsonResponse(state)


@transaction.atomic
def acknowledge(request, raw):
    key, _, record = raw.partition(":")
    pk = record.partition(":")[0]
    if not pk.isascii() or not pk.isdigit() or len(pk) > 18 or key in ("read", "closed"):
        return False
    source = sources(request).get(key)
    if not source:
        return False
    row = source[1].filter(pk=pk).annotate(importance=priority(key)).first()
    if not row or token(key, row) != raw:
        return False
    if key == "new":
        request.user.rental_notices.filter(pk=row.pk, read_at=None).update(read_at=timezone.now())
    Acknowledgement.objects.get_or_create(
        user=request.user,
        category=key,
        object_id=row.pk,
        version=stamp(key, row),
        defaults={"priority": LEVELS[row.importance]},
    )
    return True


@never_cache
@require_http_methods(["GET", "POST"])
def reminders(request):
    if not request.user.is_authenticated:
        return JsonResponse({"active": False}, status=401)
    if request.GET.get("user") != str(request.user.pk):
        return JsonResponse({"active": False}, status=403)
    if not ready():
        return JsonResponse({"available": False}, status=503)
    if request.method == "POST":
        tokens = request.POST.getlist("token")
        if not 1 <= len(tokens) <= LIMIT:
            return JsonResponse({"error": "Invalid selection"}, status=400)
        with transaction.atomic():
            for value in sorted(set(tokens)):
                if not acknowledge(request, value):
                    transaction.set_rollback(True)
                    if request.POST.get("inbox"):
                        return redirect("inbox")
                    return JsonResponse({"error": "Refresh notifications"}, status=409)
        if request.POST.get("inbox"):
            return redirect("inbox")
    return pending(request)
