from django.urls import path

from . import views

urlpatterns = [
    path("", views.property_list, name="property-list"),
    path("new/", views.editor, {"kind": "property"}, name="property-create"),
    path("units/new/", views.editor, {"kind": "unit"}, name="unit-create"),
] + [
    path(f"{kind}/<int:pk>/{action}/", view, {"kind": kind}, name=f"{kind}-{action}")
    for kind in ("property", "unit", "tenant")
    for action, view in (("edit", views.editor), ("delete", views.remove))
]
