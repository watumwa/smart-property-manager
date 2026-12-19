from django.contrib import admin
from django.urls import include, path

from core.reports import reports
from core.views import dashboard
from operations import views as ops
from operations.landlords import owners
from rent.views import centre
from tenants import portal

urlpatterns = [
    path(f"{mode}/", centre, {"mode": mode}, name=mode)
    for mode in ("collections", "calendar", "arrears")
] + [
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
    path("accounts/", include("django.contrib.auth.urls")),
    path("", dashboard, name="dashboard"),
    path("reports/", reports, name="reports"),
    path("properties/", include("properties.urls")),
    path("tenants/", include("tenants.urls")),
    path("rent/", include("rent.urls")),
    path("payments/", include("payments.urls")),
]
