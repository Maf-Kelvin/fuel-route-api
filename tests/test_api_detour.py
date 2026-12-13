"""Detour-aware API behaviour, eligibility policy, request IDs and the map; fake provider."""

import json
from decimal import Decimal

import pytest
from django.core.cache import cache

from routing.services import factory, importer
from routing.services.osrm import RoutingTimeout, RoutingUnavailable
from tests.test_detour_planner import RoadRouter

pytestmark = pytest.mark.django_db(transaction=True)
URL = "/api/v1/route/"
BODY = {"start": "Alpha, TX", "finish": "Omega, TN"}
OVERRIDES = ("opis_id,latitude,longitude,source,verified_by\n"
             "1,35.0,-100.0,survey,tester\n2,35.1,-91.5,survey,tester\n")


def install(monkeypatch, router):
    monkeypatch.setattr(factory, "build_router", lambda: router)
    factory.get_planner.cache_clear()


@pytest.fixture
def detours(settings, monkeypatch, write_csv):
    cache.clear()
    settings.DETOUR_ENABLED = True
    settings.ALLOW_CITY_LEVEL_ROUTING = False
    settings.GAZETTEER_PATH.write_text(
        "geonameid,name,ascii_name,state,latitude,longitude,population\n"
        "1,Alpha,Alpha,TX,35.0,-100.0,10\n2,Omega,Omega,TN,35.0,-83.0,10\n"
        "3,Middle,Middle,OK,35.1,-91.5,10\n", encoding="utf-8")
    settings.OVERRIDES_PATH.write_text(OVERRIDES, encoding="utf-8")
    csv = write_csv("1,First,Rd,Alpha,TX,1,3.00", "2,Second,Rd,Middle,OK,1,2.90")
    importer.import_stations(csv)
    router = RoadRouter()
    install(monkeypatch, router)
    yield router, csv
    factory.get_planner.cache_clear()


def post(client, body=BODY, **extra):
    return client.post(URL, json.dumps(body), content_type="application/json", **extra)


def test_detour_aware_response_is_consistent(client, detours):
    router, _ = detours
    response = post(client)
    assert response.status_code == 200, response.content
    body = response.json()
    stop, journey, summary = body["fuel_stops"][0], body["journey"], body["summary"]
    assert stop["station"]["geocode"]["precision"] == "override"
    assert stop["detour"]["extra_miles"] > 10
    assert journey["total_driving_miles"] == pytest.approx(
        journey["main_route_miles"] + journey["detour_miles"], abs=0.01)
    assert journey["geometry_source"] == "routing_via_route" and journey["geometry"]
    lines = [body["origin_purchase"], *body["fuel_stops"]]
    assert sum(Decimal(x["cost"]) for x in lines) == Decimal(summary["total_fuel_cost"])
    burned = (Decimal(summary["total_gallons_purchased"])
              - Decimal(summary["fuel_remaining_gallons"])) * 10  # default 10 MPG
    assert float(burned) == pytest.approx(journey["total_driving_miles"], abs=0.05)
    assert body["metadata"]["routing_calls"] == {"route": 1, "table": 1, "via": 1, "total": 3}
    assert (router.calls, router.tables, router.vias) == (1, 1, 1)
    assert "detours excluded" not in body["metadata"]["approximations"]


def test_request_id_in_header_body_and_errors(client, detours):
    ok = post(client, HTTP_X_REQUEST_ID="client-supplied-123")
    assert ok["X-Request-ID"] == "client-supplied-123" == ok.json()["request_id"]
    generated = post(client)
    assert len(generated["X-Request-ID"]) == 8
    bad = post(client, {"start": "Alpha, TX"})
    assert bad.json()["error"]["request_id"] == bad["X-Request-ID"]
    hostile = post(client, {"start": "x"}, HTTP_X_REQUEST_ID="<script>alert(1)</script>")
    assert "<" not in hostile["X-Request-ID"]


def test_cache_hit_makes_no_provider_calls_and_map_works_for_both(client, detours):
    router, _ = detours
    first = post(client).json()
    before = (router.calls, router.tables, router.vias)
    second = post(client).json()
    assert second["metadata"]["cache"] == "hit" and second["plan_id"] == first["plan_id"]
    assert (router.calls, router.tables, router.vias) == before
    page = client.get(f"/map/{first['plan_id']}/")
    assert page.status_code == 200 and b"journey" in page.content and b"detour" in page.content


def test_new_dataset_version_invalidates_cached_plans(client, detours, settings):
    _, csv = detours
    assert post(client).json()["metadata"]["cache"] == "miss"
    settings.OVERRIDES_PATH.write_text(OVERRIDES.replace("-91.5,survey", "-91.4,survey"),
                                       encoding="utf-8")
    importer.import_stations(csv)
    assert post(client).json()["metadata"]["cache"] == "miss"


def test_city_level_stations_are_not_used_under_the_default_policy(client, detours, settings):
    _, csv = detours
    settings.OVERRIDES_PATH.write_text("opis_id,latitude,longitude,source,verified_by\n",
                                       encoding="utf-8")
    importer.import_stations(csv, preserve=False)  # now everything is city-level
    factory.get_planner.cache_clear()
    response = post(client)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "NO_ORIGIN_FUEL_PRICE"
    settings.ALLOW_CITY_LEVEL_ROUTING = True  # explicit opt-in, labelled as approximate
    factory.get_planner.cache_clear()
    assert post(client).status_code == 200


@pytest.mark.parametrize("failure, status, code", [
    (RoutingUnavailable("down"), 503, "ROUTING_UNAVAILABLE"),
    (RoutingTimeout("slow"), 504, "ROUTING_TIMEOUT"),
])
def test_table_failures_are_structured_and_hide_internals(client, detours, monkeypatch,
                                                          failure, status, code):
    install(monkeypatch, RoadRouter(fail=failure))
    response = post(client)
    assert response.status_code == status
    error = response.json()["error"]
    assert error["code"] == code and error["request_id"] and "Traceback" not in response.text
    cache.clear()
    install(monkeypatch, RoadRouter())
    assert post(client).status_code == 200  # nothing bad was cached


def test_detour_that_breaks_feasibility_returns_422_with_details(client, detours, monkeypatch,
                                                                  settings):
    install(monkeypatch, RoadRouter(out=80.0, back=80.0))
    settings.DETOUR_MAX_EXTRA_MILES = 5000
    factory.get_planner.cache_clear()
    response = post(client)
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "NO_FEASIBLE_FUEL_PLAN"
    assert error["details"]["detour_candidates_evaluated"] == 1


def test_degraded_journey_still_returns_a_plan_and_a_working_map(client, detours, monkeypatch):
    install(monkeypatch, RoadRouter(via_fail=RoutingUnavailable("x")))
    body = post(client).json()
    assert body["metadata"]["degraded"] is True and body["journey"]["geometry"] is None
    assert client.get(f"/map/{body['plan_id']}/").status_code == 200


@pytest.mark.parametrize("body, status, code", [
    ({"start": "35,-100", "finish": "35,-100"}, 400, "VALIDATION_ERROR"),
    ({"start": "64.2,-149.5", "finish": "35,-83"}, 422, "UNSUPPORTED_REGION"),  # Alaska
    ({"start": "21.3,-157.8", "finish": "35,-83"}, 422, "UNSUPPORTED_REGION"),  # Hawaii
    ({"start": "95,-100", "finish": "35,-83"}, 400, "VALIDATION_ERROR"),
])
def test_invalid_locations_never_reach_the_provider(client, detours, body, status, code):
    router, _ = detours
    response = post(client, body)
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    assert (router.calls, router.tables, router.vias) == (0, 0, 0)
