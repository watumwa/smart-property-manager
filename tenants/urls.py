from django.urls import path

from movein import inspections
from . import views, workflow, financial

urlpatterns = [
    path("inspections/", inspections.register, name="inspection-list"),
    path("inspections/<int:pk>/", inspections.detail, name="inspection"),
    path("inspections/photos/<int:pk>/", inspections.photo, name="inspection-photo"),
    path('financial/', financial.directory, name='tenant-financial-directory'),
    path('<int:pk>/financial/', financial.profile, name='tenant-financial-profile'),
    path("tenancies/<int:pk>/change/", workflow.change, name="lease-change"),
    path("", views.tenant_list, name="tenant-list"),
    path("new/", workflow.onboard, name="tenant-create"),
    path("tenancies/new/", workflow.onboard, {"existing": True}, name="tenancy-create"),
    path(
        "tenancies/<int:pk>/statement/",
        views.tenancy_statement,
        name="tenancy-statement",
    ),
]
