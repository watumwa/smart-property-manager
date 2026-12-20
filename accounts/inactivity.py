"""Server-side idle deadlines shared by the workspace, portal and Django admin."""
import time

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

LAST = "last_user_activity"


def timeout(user):
    if user.is_superuser:
        role = "ADMIN"
    elif getattr(user, "rental_account", None):
        role = "TENANT"
    else:
        default = "ADMIN" if user.is_staff else "STAFF"
        role = getattr(getattr(user, "staff_profile", None), "role", default)
    return settings.IDLE_MINUTES[role] * 60


def renew(request, seconds):
    request.session[LAST] = int(time.time())
    request.session.set_expiry(seconds)


@receiver(user_logged_in)
def start_timer(sender, request, user, **kwargs):
    if request is not None:
        renew(request, timeout(user))


class InactivityMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if hasattr(request, "idle_seconds"):
            add_never_cache_headers(response)
        return response

    def process_view(self, request, view, args, kwargs):
        if not request.user.is_authenticated:
            return
        name = request.resolver_match.view_name
        seconds = timeout(request.user)
        last = request.session.get(LAST)
        now = int(time.time())
        if last is not None and now >= last + seconds:
            logout(request)
            if name in {"session-idle", "collector-session", "cash-sync", "notification-reminders"}:
                return JsonResponse({"active": False}, status=401)
            return redirect(reverse("login") + "?expired=1")

        # Asset loads, polling, automatic retries and background sync are passive.
        passive = name in {"collector-session", "session-idle", "cash-sync", "health-live", "health-ready", "notification-reminders"} or name.startswith("pwa-")
        navigation = (
            request.method == "GET"
            and request.headers.get("Sec-Fetch-Mode", "navigate") == "navigate"
            and "prefetch" not in request.headers.get("Purpose", "")
            and "prefetch" not in request.headers.get("Sec-Purpose", "")
        )
        if last is None or (not passive and (navigation or request.method == "POST")):
            renew(request, seconds)
        if not name.startswith("pwa-"):
            request.idle_seconds = seconds


@never_cache
@require_http_methods(["GET", "POST"])
def session_idle(request):
    if not request.user.is_authenticated:
        return JsonResponse({"active": False}, status=401)
    if request.method == "POST":
        if request.POST.get("user") != str(request.user.pk):
            return JsonResponse({"active": False}, status=403)
        renew(request, request.idle_seconds)
    return JsonResponse({
        "user": str(request.user.pk),
        "remaining": max(0, request.session[LAST] + request.idle_seconds - int(time.time())),
    })
