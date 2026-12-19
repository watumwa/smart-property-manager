from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect

class CollectorBoundary:
    """Restrict collector accounts at the resolved-view boundary."""
    allowed = frozenset({"collector-workspace","cash-sync","cash-custody","cash-handover-submit","record-cash-payment","payment-receipt","logout","password_change","password_change_done","pwa-manifest","pwa-worker","pwa-icon","pwa-icon-192","pwa-icon-512","pwa-offline"})

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        profile = getattr(user, "staff_profile", None)
        if not user.is_authenticated or user.is_superuser or getattr(profile,"role",None) != "COLLECTOR":
            return None
        request.collector = True
        name = request.resolver_match.url_name
        if name == "logout":
            return None
        if not profile.is_active or not user.is_active:
            raise PermissionDenied
        if name in self.allowed:
            return None
        if request.method in ("GET","HEAD"):
            return redirect("collector-workspace")
        raise PermissionDenied
