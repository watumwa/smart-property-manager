from django.contrib import admin
from django.urls import include, path

from core.views import dashboard
from rent.views import centre

urlpatterns = [
    path(f"{mode}/", centre, {"mode": mode}, name=mode)
    for mode in ("collections", "calendar", "arrears")
] + [
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),
    path("", dashboard, name="dashboard"),
    path("properties/", include("properties.urls")),
    path("tenants/", include("tenants.urls")),
    path("rent/", include("rent.urls")),
    path("payments/", include("payments.urls")),
]
