from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.contrib.auth import logout
from django.http import JsonResponse
from django.urls import reverse
from django.utils.cache import add_never_cache_headers

from .collector_login import COLLECTOR_TIMEOUT, is_collector


class CollectorBoundary:
    """Restrict collector accounts at the resolved-view boundary."""
    allowed = frozenset({"collector-workspace","cash-sync","cash-custody","cash-handover-submit","record-cash-payment","payment-receipt","logout","password_change","password_change_done","pwa-manifest","pwa-worker","pwa-icon","pwa-icon-192","pwa-icon-512","pwa-offline"})

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(request, "collector", False):
            add_never_cache_headers(response)
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        name = request.resolver_match.url_name
        if not user.is_authenticated:
            if name == "cash-sync":
                return JsonResponse({"error": "Sign in again to sync."}, status=401)
            if request.method == "POST" and name in {"cash-handover-submit", "record-cash-payment", "password_change"}:
                return redirect(reverse("login") + "?expired=1")
            return None
        if not is_collector(user):
            return None
        request.collector = True
        if name == "logout":
            return None
        if not user.staff_profile.is_active or not user.is_active:
            logout(request)
            raise PermissionDenied
        if name == "collector-session":
            return None
        if name in self.allowed:
            if not name.startswith("pwa-"):
                request.session.set_expiry(COLLECTOR_TIMEOUT)
            return None
        if request.method in ("GET", "HEAD"):
            return redirect("collector-workspace")
        raise PermissionDenied
