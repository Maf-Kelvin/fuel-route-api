"""HTTP behaviour against db_test and the test Redis, with a fake router."""

import json

import pytest
from django.core.cache import cache

from routing.services import factory, importer
from tests.test_planner import StraightRouter

pytestmark = pytest.mark.django_db(transaction=True)
URL = "/api/v1/route/"
BODY = {"start": "Alpha, TX", "finish": "Omega, TN"}


@pytest.fixture
def router(monkeypatch):
    cache.clear()  # the test Redis database only
    fake = StraightRouter()
    monkeypatch.setattr(factory, "build_router", lambda: fake)
    factory.get_planner.cache_clear()
    yield fake
    factory.get_planner.cache_clear()


@pytest.fixture
def data(router, write_csv, settings):
    settings.GAZETTEER_PATH.write_text(
        "geonameid,name,ascii_name,state,latitude,longitude,population\n"
        "1,Alpha,Alpha,TX,35.0,-100.0,10\n2,Omega,Omega,TN,35.0,-83.0,10\n"
        "3,Middle,Middle,OK,35.0,-91.5,10\n", encoding="utf-8")
    importer.import_stations(write_csv(
        "1,First,Rd,Alpha,TX,1,3.00", "2,Second,Rd,Middle,OK,1,2.90"))


def post(client, body, content_type="application/json"):
    return client.post(URL, json.dumps(body), content_type=content_type)


def test_plan_map_and_cache(client, data, router):
    first = post(client, BODY)
    assert first.status_code == 200, first.content
    assert first.json()["summary"]["total_fuel_cost"] == "283.20"
    assert first.json()["map_url"].startswith("http://localhost:8000/map/")
    assert post(client, BODY).json()["metadata"]["cache"] == "hit"
    assert router.calls == 1

    page = client.get(f"/map/{first.json()['plan_id']}/")
    assert page.status_code == 200
    assert b"leaflet" in page.content
    assert page["Referrer-Policy"] == "strict-origin-when-cross-origin"


@pytest.mark.parametrize("body", [
    {"start": "Alpha, TX"},
    {**BODY, "extra": 1},
    {**BODY, "vehicle": {"mpg": 7.123}},
    {**BODY, "vehicle": {"max_range_miles": 10}},
    {**BODY, "finish": "somewhere"},
])
def test_invalid_requests(client, data, body):
    response = post(client, body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


def test_protocol_errors(client, router):
    assert client.get(URL).json()["error"]["code"] == "METHOD_NOT_ALLOWED"
    assert post(client, BODY, "text/plain").status_code == 415
    assert client.get("/nope/").json()["error"]["code"] == "NOT_FOUND"
    assert client.get("/map/0123456789abcdef/").status_code == 404


def test_before_any_import(client, router):
    response = post(client, BODY)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "STATION_DATA_UNAVAILABLE"


def test_openapi_schema_is_served(client):
    response = client.get("/api/schema/")
    assert response.status_code == 200
    assert b"openapi: 3.0.3" in response.content
