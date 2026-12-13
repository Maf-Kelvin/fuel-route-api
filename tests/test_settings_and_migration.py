"""New configuration is validated; migration 0002 keeps data and can be reversed."""

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from config import settings as base


@pytest.mark.parametrize("name, value", [
    ("GEOCODE_MIN_CONFIDENCE", "0.2"), ("GEOCODE_MIN_CONFIDENCE", "high"),
    ("DETOUR_MAX_CANDIDATES", "0"), ("DETOUR_MAX_TABLE_CALLS", "11"),
    ("DETOUR_MAX_EXTRA_MILES", "-1"), ("OSRM_TABLE_MAX_COORDINATES", "2"),
])
def test_invalid_numbers_fail_at_startup(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    bounds = {"GEOCODE_MIN_CONFIDENCE": (0.5, 1.0), "DETOUR_MAX_CANDIDATES": (1, 500),
              "DETOUR_MAX_TABLE_CALLS": (1, 10), "DETOUR_MAX_EXTRA_MILES": (0.1, 100),
              "OSRM_TABLE_MAX_COORDINATES": (4, 10000)}[name]
    with pytest.raises(ImproperlyConfigured):
        base._number(name, "1", *bounds)


def test_valid_numbers_and_defaults(monkeypatch):
    monkeypatch.setenv("X_SETTING", "0.9")
    assert base._number("X_SETTING", "1", 0.5, 1.0) == 0.9
    assert base._number("X_UNSET_SETTING", "20", 1, 500) == 20


@pytest.mark.parametrize("value, expected", [("true", True), ("FALSE", False), (" True ", True)])
def test_flags_accept_only_true_or_false(monkeypatch, value, expected):
    monkeypatch.setenv("X_FLAG", value)
    assert base._flag("X_FLAG", "false") is expected
    monkeypatch.setenv("X_FLAG", "yes")
    with pytest.raises(ImproperlyConfigured):
        base._flag("X_FLAG", "false")


def test_defaults_match_the_documented_values():
    assert base.DETOUR_MAX_CANDIDATES == 20 and base.DETOUR_MAX_TABLE_CALLS == 3
    assert base.DETOUR_ANCHOR_OFFSETS_MILES == (-2.0, 0.0, 2.0)
    assert base.GEOCODE_MIN_CONFIDENCE == 0.85 and base.ALLOW_CITY_LEVEL_ROUTING is False
    assert base.DETOUR_ENABLED is True and base.OSRM_TABLE_MAX_COORDINATES == 100


@pytest.mark.django_db(transaction=True)
def test_migration_0002_preserves_stations_and_can_be_reversed():
    executor = MigrationExecutor(connection)
    executor.migrate([("routing", "0001_initial")])
    old_apps = executor.loader.project_state([("routing", "0001_initial")]).apps
    Station = old_apps.get_model("routing", "FuelStation")
    Run = old_apps.get_model("routing", "ImportRun")
    run = Run.objects.create(status="succeeded", dataset_version="v", import_logic_version="4")
    common = dict(name="n", address="a", city="c", state="TX", rack_id=1, price=3, price_min=3,
                  price_max=3, observation_count=1, import_run=run)
    Station.objects.create(opis_id=1, geocode_status="matched", latitude=35, longitude=-100,
                           **common)
    Station.objects.create(opis_id=2, geocode_status="override", latitude=36, longitude=-101,
                           **common)
    Station.objects.create(opis_id=3, geocode_status="unresolved", **common)

    executor = MigrationExecutor(connection)
    executor.migrate([("routing", "0002_geocode_provenance")])
    new_apps = executor.loader.project_state([("routing", "0002_geocode_provenance")]).apps
    rows = {s.opis_id: s for s in new_apps.get_model("routing", "FuelStation").objects.all()}
    assert (rows[1].latitude, rows[1].geocode_precision, rows[1].geocode_method) == (
        35.0, "city_centroid", "gazetteer_city")
    assert rows[2].geocode_precision == "city_centroid"  # city-keyed overrides stay city-level
    assert rows[3].geocode_precision == "none" and rows[3].latitude is None
    assert not any(s.routing_eligible for s in rows.values())  # nothing is silently promoted

    executor = MigrationExecutor(connection)
    executor.migrate([("routing", "0001_initial")])  # rollback
    back = executor.loader.project_state([("routing", "0001_initial")]).apps
    assert back.get_model("routing", "FuelStation").objects.count() == 3
    MigrationExecutor(connection).migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())
