"""Station geocoding: OSM tiers, overrides, provenance, cache, preservation."""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from routing.models import FuelStation, ImportRun
from routing.services import importer
from routing.services.geocoding import Gazetteer, GeocodingError, load_station_overrides
from routing.services.station_geocoder import (
    GeocodeConfig, OsmData, OsmFuel, OsmJunction, StationGeocoder, parse_station,
)

PLACES = ("geonameid,name,ascii_name,state,latitude,longitude,population\n"
          "1,Tomah,Tomah,WI,43.978,-90.504,9000\n"
          "2,Twin,Twin,WI,44.0,-90.0,10\n3,Twin,Twin,WI,45.0,-91.0,9\n")


def gazetteer(tmp_path, text=PLACES):
    path = tmp_path / "places.csv"
    path.write_text(text, encoding="utf-8")
    return Gazetteer.load(path, None)


def fuel(osm_id, lat, lon, name="", brand="", ref="", city="", state="WI", branch=""):
    return OsmFuel(osm_id, lat, lon, name, brand, "", ref, branch, city, state, "")


def station(ident=1, name="PILOT TRAVEL CENTER #123", address="I-90, EXIT 143 & US-12",
            city="Tomah", state="WI"):
    return SimpleNamespace(opis_id=ident, name=name, address=address, city=city, state=state)


def geocoder(tmp_path, fuels=(), junctions=(), overrides=None, version="osm:test", **config):
    osm = OsmData(fuels, junctions, version)
    return StationGeocoder(gazetteer(tmp_path), overrides or {}, osm,
                           GeocodeConfig(**config), gazetteer_hash="g")


def test_parse_station_reads_store_exit_and_highways():
    parsed = parse_station("LOVES TRAVEL STOP #0606", "I-44, EXIT 283 & US-69", "Big Cabin", "OK")
    assert (parsed.store_number, parsed.exit_number) == ("606", "283")
    assert parsed.highways == {"I 44", "US 69"}
    assert parsed.name_tokens == ("loves",)
    assert parsed.normalized_address == "I-44 EXIT 283 & US-69, BIG CABIN, OK"


def test_store_number_match_is_high_confidence_and_eligible(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot Travel Center", ref="123")])
    found = g.locate(station())
    assert (found.status, found.precision, found.eligible) == ("osm_match", "osm_point", True)
    assert found.confidence == 0.97 and found.method == "osm_store_number"
    assert (found.latitude, found.longitude) == (43.97, -90.5)
    assert found.provider == "osm-offline" and found.source_version == "osm:test"


def test_normalized_city_match_without_store_number(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot", city="TOMAH")])
    found = g.locate(station())
    assert (found.status, found.confidence, found.eligible) == ("osm_match", 0.90, True)
    assert found.detail["evidence"] == ["name", "city"]


def test_conflicting_store_number_is_evidence_against(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot", ref="999", city="Tomah")])
    assert g.locate(station()).precision == "city_centroid"


def test_two_equal_candidates_are_ambiguous_and_ineligible(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot", city="Tomah"),
                            fuel("n2", 43.99, -90.45, "Pilot", city="Tomah")])
    found = g.locate(station())
    assert (found.status, found.eligible) == ("ambiguous", False)
    assert found.detail["candidates"] == 2


def test_node_and_way_of_one_station_are_one_candidate(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot", city="Tomah"),
                            fuel("w1", 43.9701, -90.5001, "Pilot", city="Tomah")])
    assert g.locate(station()).status == "osm_match"


def test_near_city_centre_only_is_lower_confidence_and_ineligible(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.98, -90.5, "Pilot")])  # no OSM city
    found = g.locate(station())
    assert (found.status, found.confidence, found.eligible) == ("osm_match", 0.70, False)


def test_confidence_threshold_is_configurable(tmp_path):
    f = [fuel("n1", 43.97, -90.5, "Pilot", city="Tomah")]
    assert geocoder(tmp_path, f, min_confidence=0.95).locate(station()).eligible is False


def test_exit_inference_is_not_exact_or_eligible(tmp_path):
    junction = OsmJunction("j1", 43.99, -90.45, "143", "", frozenset({"I 90"}))
    g = geocoder(tmp_path, [fuel("n9", 43.991, -90.451, "Some Other Name")], [junction])
    found = g.locate(station())
    assert (found.status, found.precision, found.eligible) == (
        "inferred_exit", "exit_inferred", False)
    assert found.confidence < 0.85 and found.method == "exit_inference"


def test_exit_without_nearby_fuel_uses_the_junction_labelled_as_such(tmp_path):
    junction = OsmJunction("j1", 43.99, -90.45, "143", "", frozenset({"I 90"}))
    found = geocoder(tmp_path, [fuel("n9", 10, 10, "x")], [junction]).locate(station())
    assert (found.method, found.eligible) == ("exit_junction", False)


def test_exit_with_wrong_highway_does_not_match(tmp_path):
    junction = OsmJunction("j1", 43.99, -90.45, "143", "", frozenset({"I 94"}))
    found = geocoder(tmp_path, [fuel("n9", 10, 10, "x")], [junction]).locate(station())
    assert found.precision == "city_centroid"


def test_city_fallback_is_never_silently_exact(tmp_path):
    found = geocoder(tmp_path).locate(station())
    assert (found.status, found.precision, found.eligible) == ("matched", "city_centroid", False)
    assert found.method == "gazetteer_city"


def test_unknown_city_is_unresolved_without_coordinates(tmp_path):
    found = geocoder(tmp_path).locate(station(city="Nowhere"))
    assert (found.status, found.latitude, found.precision) == ("unresolved", None, "none")


def test_station_override_wins_and_is_eligible(tmp_path):
    from routing.services.geocoding import StationOverride
    override = StationOverride(1, 44.1, -90.1, "site visit", "ops")
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot", ref="123")], overrides={1: override})
    found = g.locate(station())
    assert (found.status, found.precision, found.eligible, found.provider) == (
        "override", "override", True, "manual")
    assert (found.latitude, found.longitude) == (44.1, -90.1)
    assert found.detail["verified_by"] == "ops"


def test_two_stations_claiming_one_feature_are_demoted(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot", city="Tomah")])
    results = g.locate_all([station(1), station(2, name="PILOT #77")])
    assert [r.eligible for r in results.values()] == [False, False]
    assert all("conflict" in r.detail for r in results.values())
    assert results.stats["conflicts"] == 2


def test_store_number_decides_a_conflict(tmp_path):
    g = geocoder(tmp_path, [fuel("n1", 43.97, -90.5, "Pilot", ref="123", city="Tomah")])
    results = g.locate_all([station(1), station(2, name="PILOT #77")])
    assert results[1].eligible is True and results[2].eligible is False


def test_cache_hits_and_invalidation(tmp_path):
    f = [fuel("n1", 43.97, -90.5, "Pilot", ref="123")]
    g = geocoder(tmp_path, f)
    first = g.locate_all([station()])
    again = g.locate_all([station()], previous=first)
    assert (first.stats, again.stats) == ({"computed": 1}, {"cache_hit": 1})
    for changed in (geocoder(tmp_path, f, min_confidence=0.9),  # thresholds
                    geocoder(tmp_path, f + [fuel("n2", 1, 1, "x")]),  # OSM data
                    ):
        if changed.osm.fuel != g.osm.fuel:
            changed.osm.source_version = "osm:other"
        assert changed.locate_all([station()], previous=first).stats == {"computed": 1}
    assert g.locate_all([station(address="I-90, EXIT 144")], previous=first).stats["computed"] == 1


def test_override_edit_invalidates_only_that_station(tmp_path):
    from routing.services.geocoding import StationOverride
    g = geocoder(tmp_path)
    first = g.locate_all([station(1), station(2, city="Tomah")])
    g.overrides = {1: StationOverride(1, 44.1, -90.1, "visit", "ops")}
    second = g.locate_all([station(1), station(2, city="Tomah")], previous=first)
    assert second.stats == {"computed": 1, "cache_hit": 1}
    assert second[1].status == "override"


def test_better_previous_osm_match_survives_a_failed_rematch(tmp_path):
    f = [fuel("n1", 43.97, -90.5, "Pilot", ref="123")]
    first = geocoder(tmp_path, f).locate_all([station()])
    lost = geocoder(tmp_path, version="osm:empty")  # the OSM data is gone
    degraded = lost.locate_all([station()], previous=first)
    kept = degraded[1]
    assert (kept.status, kept.eligible, kept.latitude) == ("osm_match", True, 43.97)
    assert kept.detail["preserved"] is True and degraded.stats["preserved_previous"] == 1
    reset = lost.locate_all([station()], previous=first, preserve=False)
    assert reset[1].precision == "city_centroid"


def test_station_override_file_validation(tmp_path):
    path = tmp_path / "o.csv"
    header = "opis_id,latitude,longitude,source,verified_by\n"
    path.write_text(header + "7,40.5,-90.2,survey,ops\n", encoding="utf-8")
    assert load_station_overrides(path)[7].verified_by == "ops"
    bad = {
        "city,state,latitude,longitude,source\nX,TX,30,-97,y\n": "retired",
        header + "7,40.5,-90.2,,ops\n": "source",
        header + "7,40.5,-90.2,s,\n": "verified_by",
        header + "7,60,-90.2,s,o\n": "contiguous",
        header + "7,40,-90,s,o\n7,41,-90,s,o\n": "duplicate",
        header + "x,40,-90,s,o\n": "opis_id",
    }
    for text, fragment in bad.items():
        path.write_text(text, encoding="utf-8")
        with pytest.raises(GeocodingError, match=fragment):
            load_station_overrides(path)
    assert load_station_overrides(tmp_path / "absent.csv") == {}


# ---- import workflow ---------------------------------------------------------------

pytestmark_db = pytest.mark.django_db(transaction=True)
ROW = "1,PILOT TRAVEL CENTER #123,I-90 EXIT 143,Tomah,WI,10,3.00"
FUEL_HEADER = "osm_id,lat,lon,name,brand,operator,ref,branch,city,state,street\n"
JUNCTION_HEADER = "osm_id,lat,lon,exit_ref,name,highways\n"


@pytest.fixture
def osm_files(settings, tmp_path):
    settings.OSM_FUEL_PATH = tmp_path / "osm_fuel.csv"
    settings.OSM_JUNCTIONS_PATH = tmp_path / "osm_junctions.csv"
    settings.GAZETTEER_PATH.write_text(PLACES, encoding="utf-8")

    def write(fuel_rows=()):
        settings.OSM_FUEL_PATH.write_text(FUEL_HEADER + "".join(fuel_rows), encoding="utf-8")
        settings.OSM_JUNCTIONS_PATH.write_text(JUNCTION_HEADER, encoding="utf-8")

    return write


OSM_ROW = "n1,43.97,-90.5,Pilot Travel Center,Pilot,,123,,Tomah,WI,\n"


@pytestmark_db
def test_import_stores_provenance_and_eligibility(write_csv, osm_files):
    osm_files([OSM_ROW])
    run = importer.import_stations(write_csv(ROW))
    row = FuelStation.objects.get(opis_id=1)
    assert (row.geocode_status, row.geocode_precision, row.routing_eligible) == (
        "osm_match", "osm_point", True)
    assert row.geocode_provider == "osm-offline" and row.geocode_confidence == 0.97
    assert row.geocode_source_version.startswith("osm:") and row.geocode_input_hash
    assert row.normalized_address == "I-90 EXIT 143, TOMAH, WI"
    assert row.geocode_detail["osm_id"] == "n1" and row.geocoded_at
    assert row.address == "I-90 EXIT 143"  # original preserved
    coverage = run.report["geocoding"]
    assert coverage["categories"]["osm_high_confidence"]["count"] == 1
    assert coverage["routing_eligible"] == {"count": 1, "share": 1.0}


@pytest.mark.parametrize("allow", [False, True])
@pytest.mark.django_db(transaction=True)
def test_city_level_station_is_labelled_and_policy_controlled(
        write_csv, osm_files, settings, allow):
    osm_files()
    importer.import_stations(write_csv(ROW))
    row = FuelStation.objects.get(opis_id=1)
    assert (row.geocode_precision, row.routing_eligible) == ("city_centroid", False)
    settings.ALLOW_CITY_LEVEL_ROUTING = allow
    assert FuelStation.objects.routable().count() == (1 if allow else 0)


@pytestmark_db
def test_osm_change_creates_a_new_dataset_version(write_csv, osm_files):
    osm_files()
    first = importer.import_stations(write_csv(ROW))
    osm_files([OSM_ROW])
    second = importer.import_stations(write_csv(ROW))
    assert second.dataset_version != first.dataset_version
    assert FuelStation.objects.get().geocode_status == "osm_match"


@pytestmark_db
def test_threshold_change_creates_a_new_dataset_version(write_csv, osm_files, settings):
    osm_files([OSM_ROW])
    first = importer.import_stations(write_csv(ROW))
    settings.GEOCODE_MIN_CONFIDENCE = 0.99
    second = importer.import_stations(write_csv(ROW))
    assert second.dataset_version != first.dataset_version
    assert FuelStation.objects.get().routing_eligible is False


@pytestmark_db
def test_reimport_with_new_prices_hits_the_geocode_cache(write_csv, osm_files, monkeypatch):
    osm_files([OSM_ROW])
    importer.import_stations(write_csv(ROW))
    calls = []
    real = StationGeocoder.locate
    monkeypatch.setattr(StationGeocoder, "locate", lambda self, s: calls.append(s) or real(self, s))
    run = importer.import_stations(write_csv(ROW.replace("3.00", "2.80"), name="new.csv"))
    assert calls == [] and run.report["geocoding"]["cache"] == {"cache_hit": 1}
    assert FuelStation.objects.get().price == Decimal("2.80")


@pytestmark_db
def test_override_file_is_applied_and_versioned(write_csv, osm_files, settings):
    osm_files([OSM_ROW])
    first = importer.import_stations(write_csv(ROW))
    settings.OVERRIDES_PATH.write_text(
        "opis_id,latitude,longitude,source,verified_by\n1,44.1,-90.1,site visit,ops\n",
        encoding="utf-8")
    second = importer.import_stations(write_csv(ROW))
    row = FuelStation.objects.get()
    assert second.dataset_version != first.dataset_version
    assert (row.geocode_status, row.latitude, row.geocode_provider) == ("override", 44.1, "manual")


@pytestmark_db
def test_failed_rematch_keeps_the_stored_verified_coordinate(write_csv, osm_files):
    osm_files([OSM_ROW])
    importer.import_stations(write_csv(ROW))
    osm_files()  # extract now has no match
    importer.import_stations(write_csv(ROW))
    row = FuelStation.objects.get()
    assert (row.geocode_status, row.latitude, row.routing_eligible) == ("osm_match", 43.97, True)
    assert row.geocode_detail["preserved"] is True
    importer.import_stations(write_csv(ROW), preserve=False)
    assert FuelStation.objects.get().geocode_precision == "city_centroid"


@pytestmark_db
def test_provider_data_error_fails_the_run_and_keeps_old_coordinates(
        write_csv, osm_files, settings):
    osm_files([OSM_ROW])
    importer.import_stations(write_csv(ROW))
    settings.OSM_FUEL_PATH.write_text("osm_id,lat\nn1,1\n", encoding="utf-8")  # corrupt extract
    with pytest.raises(GeocodingError):
        importer.import_stations(write_csv(ROW))
    assert ImportRun.objects.filter(status="failed").count() == 1
    assert FuelStation.objects.get().latitude == 43.97


@pytestmark_db
def test_missing_address_is_rejected_and_unknown_city_never_gets_coordinates(write_csv, osm_files):
    osm_files([OSM_ROW])
    run = importer.import_stations(write_csv(
        "5,PILOT #9,,Tomah,WI,10,3.0", "6,PILOT #9,Rd 1,Nowhere,WI,10,3.0"))
    assert run.report["rows"]["rejected"] == 1  # the missing address
    row = FuelStation.objects.get()
    assert (row.opis_id, row.geocode_status, row.latitude, row.routing_eligible) == (
        6, "unresolved", None, False)


@pytestmark_db
def test_geocoding_report_command_prints_measured_categories(write_csv, osm_files, capsys):
    from django.core.management import call_command
    osm_files([OSM_ROW])
    importer.import_stations(write_csv(ROW, "2,PILOT #9,Rd 1,Nowhere,WI,10,3.0"))
    call_command("geocoding_report", "--unresolved", "5")
    out = capsys.readouterr().out
    assert "osm_high_confidence" in out and "unresolved" in out
    assert "Eligible for route planning: 1 (50.00%)" in out
    assert "unresolved 2:" in out
    call_command("geocoding_report", "--json")
    assert '"eligible_unique_stations": 2' in capsys.readouterr().out


@pytestmark_db
def test_geocoding_report_without_an_import_is_a_clean_error():
    from django.core.management import call_command
    from django.core.management.base import CommandError
    with pytest.raises(CommandError):
        call_command("geocoding_report")
