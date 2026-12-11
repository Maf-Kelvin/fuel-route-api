"""URL routes."""

from django.urls import path, register_converter

from routing import views


class PlanId:
    regex = "[0-9a-f]{16}"

    def to_python(self, value: str) -> str:
        return value

    def to_url(self, value: str) -> str:
        return value


register_converter(PlanId, "plan")

urlpatterns = [
    path("api/v1/route/", views.RouteView.as_view(), name="route"),
    path("api/schema/", views.schema_view, name="schema"),
    path("map/<plan:plan_id>/", views.map_view, name="map"),
]

handler404 = "routing.errors.not_found"
handler500 = "routing.errors.server_error"
