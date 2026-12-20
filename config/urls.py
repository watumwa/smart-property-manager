from django.contrib import admin
from django.contrib.auth.views import PasswordChangeDoneView, PasswordChangeView
from django.urls import include, path

from acknowledgements.views import reminders
from accounts.inactivity import session_idle
from accounts.collector_login import WorkspaceLoginView, collector_session
from core.insights import insights
from core.reports import reports
from core.views import dashboard
from core import pwa, health
from operations import views as ops
from operations.landlords import owners
from rent.views import centre
from rent import accountability
from tenants import portal

urlpatterns = [
    path(f"{mode}/", centre, {"mode": mode}, name=mode)
    for mode in ("collections", "calendar", "arrears")
] + [
    path("follow-up/", accountability.centre, name="accountability"),
    path("inbox/reminders/", reminders, name="notification-reminders"),
    path("accounts/session/", session_idle, name="session-idle"),
    path("healthz/", health.live, name="health-live"),
    path("readyz/", health.ready, name="health-ready"),
    path("manifest.webmanifest", pwa.manifest, name="pwa-manifest"),
    path("service-worker.js", pwa.worker, name="pwa-worker"),
    path("app-icon.svg", pwa.icon, name="pwa-icon"),
    path("app-icon-192.png", pwa.png_icon, {"size": 192}, name="pwa-icon-192"),
    path("app-icon-512.png", pwa.png_icon, {"size": 512}, name="pwa-icon-512"),
    path("offline/", pwa.offline, name="pwa-offline"),
    path("landlords/", owners, name="owner-list"),
    path("landlords/<int:pk>/", owners, name="owner-account"),
    path("operations/<str:kind>/", ops.register, name="register"),
    path("operations/<str:kind>/new/", ops.edit, name="operation-new"),
    path("operations/<str:kind>/<int:pk>/edit/", ops.edit, name="operation-edit"),
    path(
        "operations/<str:kind>/<int:pk>/status/",
        ops.transition,
        name="operation-status",
    ),
    path("portal/", portal.home, name="portal"),
    path("portal/password/", portal.password, name="portal-password"),
    path("portal/sms/", portal.sms, name="portal-sms"),
    path("inbox/mobile/<int:pk>/", portal.recheck, name="mobile-recheck"),
    path("portal/pay/", portal.mobile_start, name="mobile-start"),
    path("inbox/", portal.inbox, name="inbox"),
    path("agreements/<int:pk>/file/", portal.agreement, name="tenant-file"),
    path("agreements/<int:pk>/access/", portal.access, name="portal-access"),
    path("admin/", admin.site.urls),
    # Keep the rental workspace separate from the admin site's password templates.
    path(
        "accounts/password_change/",
        PasswordChangeView.as_view(template_name="accounts/password.html"),
        name="password_change",
    ),
    path(
        "accounts/password_change/done/",
        PasswordChangeDoneView.as_view(template_name="accounts/password.html"),
        name="password_change_done",
    ),
    path("accounts/collector-session/", collector_session, name="collector-session"),
    path("accounts/login/", WorkspaceLoginView.as_view(), name="login"),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", dashboard, name="dashboard"),
    path("insights/", insights, name="insights"),
    path("reports/", reports, name="reports"),
    path("properties/", include("properties.urls")),
    path("tenants/", include("tenants.urls")),
    path("rent/", include("rent.urls")),
    path("payments/", include("payments.urls")),
]
