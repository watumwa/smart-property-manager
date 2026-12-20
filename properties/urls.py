from django.urls import path

from . import views, gallery

urlpatterns = [
    path("photos/<int:pk>/<str:size>/", gallery.image, name="portfolio-image"),
    path("<str:kind>/<int:pk>/gallery/", gallery.gallery, name="portfolio-gallery"),
    path("unit/<int:pk>/vacancy/", gallery.vacancy, name="vacancy"),
    path("", views.property_list, name="property-list"),
    path("new/", views.editor, {"kind": "property"}, name="property-create"),
    path("units/new/", views.editor, {"kind": "unit"}, name="unit-create"),
] + [
    path(f"{kind}/<int:pk>/{action}/", view, {"kind": kind}, name=f"{kind}-{action}")
    for kind in ("property", "unit", "tenant")
    for action, view in (("edit", views.editor), ("delete", views.remove))
]
