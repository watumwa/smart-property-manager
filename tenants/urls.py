from django.urls import path

from . import views, workflow, financial

urlpatterns = [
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
