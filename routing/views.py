"""HTTP layer: parse, validate, call the planner, render."""

import json
from decimal import Decimal

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from routing.errors import error_body
from routing.request_id import current as request_id
from routing.serializers import RouteRequestSerializer
from routing.services.factory import get_planner
from routing.services.planner import CacheService, CacheUnavailable

MAX_BODY_BYTES = 10_000


class DecimalJSONParser(JSONParser):
    """Keeps decimal numbers exact instead of going through binary floats."""

    def parse(self, stream, media_type=None, parser_context=None):
        try:
            return json.loads(stream.read().decode("utf-8"), parse_float=Decimal)
        except (UnicodeDecodeError, ValueError, RecursionError) as error:
            raise ParseError() from error


class FailOpenThrottle(AnonRateThrottle):
    """A cache outage must not turn into a server error."""

    def allow_request(self, request, view) -> bool:
        try:
            return super().allow_request(request, view)
        except Exception:
            return True


class RouteView(APIView):
    """POST /api/v1/route/"""

    parser_classes = [DecimalJSONParser]
    throttle_classes = [FailOpenThrottle]

    def post(self, request) -> Response:
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY_BYTES:
            return Response(error_body("PAYLOAD_TOO_LARGE", "Request body is too large."), 413)
        serializer = RouteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        vehicle = data.get("vehicle", {})
        body, cache_status, timings = get_planner().plan(
            data["start"], data["finish"],
            vehicle.get("max_range_miles", Decimal(500)), vehicle.get("mpg", Decimal(10)),
        )
        base = settings.PUBLIC_BASE_URL.rstrip("/")  # never the request Host header
        response = Response({
            **body,
            "request_id": request_id(),
            "map_url": f"{base}/map/{body['plan_id']}/",
            "metadata": {**body["metadata"], "cache": cache_status},
        })
        response["Server-Timing"] = ", ".join(
            f"{name};dur={ms:.1f}" for name, ms in timings.items()
        )
        return response


@require_GET
def schema_view(request):
    """The hand-written OpenAPI description."""
    text = (settings.BASE_DIR / "docs" / "openapi.yaml").read_text(encoding="utf-8")
    return HttpResponse(text, content_type="application/yaml")


@require_GET
def map_view(request, plan_id: str):
    """Leaflet page for a stored plan. Makes no routing call."""
    try:
        plan = CacheService(cache).get(f"map:{plan_id}")
    except CacheUnavailable:
        response = JsonResponse(
            error_body("CACHE_UNAVAILABLE", "The plan store is unavailable."), status=503
        )
        response["Retry-After"] = "5"
        return response
    if plan is None:
        return JsonResponse(
            error_body("PLAN_NOT_FOUND", "This plan has expired or does not exist."), status=404
        )
    return render(request, "routing/map.html", {"plan": plan})
