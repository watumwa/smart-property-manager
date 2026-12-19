from django.contrib import admin
from django.urls import include, path

from core.reports import reports
from core.views import dashboard
from rent.views import centre
from tenants import portal

urlpatterns = [
    path(f"{mode}/", centre, {"mode": mode}, name=mode)
    for mode in ("collections", "calendar", "arrears")
] + [
    path("portal/", portal.home, name="portal"),
    path("portal/password/", portal.password, name="portal-password"),
    path("portal/pay/", portal.mobile_start, name="mobile-start"),
    path("inbox/", portal.inbox, name="inbox"),
    path("agreements/<int:pk>/file/", portal.agreement, name="tenant-file"),
    path("agreements/<int:pk>/access/", portal.access, name="portal-access"),
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", dashboard, name="dashboard"),
    path("reports/",reports,name="reports"),
    path("properties/", include("properties.urls")),
    path("tenants/", include("tenants.urls")),
    path("rent/", include("rent.urls")),
    path("payments/", include("payments.urls")),
]
