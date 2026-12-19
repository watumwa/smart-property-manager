from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.views import LoginView
from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

COLLECTOR_TIMEOUT = 30 * 60


def is_collector(user):
    return (
        user.is_authenticated and not user.is_superuser
        and getattr(getattr(user, "staff_profile", None), "role", None) == "COLLECTOR"
    )


class WorkspaceAuthenticationForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if is_collector(user) and not user.staff_profile.is_active:
            raise ValidationError("This collector account is inactive. Contact your manager.")


class WorkspaceLoginView(LoginView):
    authentication_form = WorkspaceAuthenticationForm

    def get_default_redirect_url(self):
        if is_collector(self.request.user):
            return reverse("collector-workspace")
        return super().get_default_redirect_url()

    def form_valid(self, form):
        response = super().form_valid(form)
        if is_collector(self.request.user):
            self.request.session.set_expiry(COLLECTOR_TIMEOUT)
        return response


@never_cache
@require_GET
def collector_session(request):
    """Check the open workspace without extending the session."""
    if not getattr(request, "collector", False):
        return JsonResponse({"active": False}, status=401)
    return JsonResponse({"collector": str(request.user.pk)})
