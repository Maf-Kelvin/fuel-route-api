"""Offline pipeline: OSM file -> extract CSVs -> matching. Needs pyosmium (else skipped)."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from routing.services.geocoding import Gazetteer
from routing.services.station_geocoder import GeocodeConfig, OsmData, StationGeocoder

pytest.importorskip("osmium")
ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "tiny_osm.osm"


@pytest.fixture(scope="module")
def extract(tmp_path_factory):
    out = tmp_path_factory.mktemp("osm")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "osm_extract.py"), str(FIXTURE),
                    "--out-dir", str(out)], check=True, capture_output=True)
    return out


def test_extract_writes_licence_and_hash_metadata(extract):
    meta = json.loads((extract / "osm_source.json").read_text())
    assert meta["licence"].startswith("Open Database License")
    assert meta["attribution"] == "© OpenStreetMap contributors"
    assert len(meta["source_sha256"]) == 64
    assert (meta["fuel_features"], meta["motorway_junctions"]) == (2, 2)


def test_extracted_features_match_stations_end_to_end(extract, tmp_path):
    places = tmp_path / "p.csv"
    places.write_text("geonameid,name,ascii_name,state,latitude,longitude,population\n"
                      "1,Vinita,Vinita,OK,36.64,-95.15,5000\n", encoding="utf-8")
    osm = OsmData.load(extract / "osm_fuel.csv", extract / "osm_junctions.csv")
    geocoder = StationGeocoder(Gazetteer.load(places, None), {}, osm, GeocodeConfig())
    love = SimpleNamespace(opis_id=1, name="LOVES TRAVEL STOP #606",
                           address="I-44, EXIT 283 & US-69", city="Big Cabin", state="OK")
    pilot = SimpleNamespace(opis_id=2, name="PILOT TRAVEL CENTER #77",
                            address="I-44, EXIT 999", city="Vinita", state="OK")
    results = geocoder.locate_all([love, pilot])
    assert (results[1].status, results[1].method, results[1].eligible) == (
        "osm_match", "osm_store_number", True)
    assert results[1].detail["osm_id"] == "n20"
    # A way (building outline) is matched through its centroid and its OSM city
    assert (results[2].status, results[2].detail["osm_id"], results[2].eligible) == (
        "osm_match", "w200", True)
    assert results[1].source_version.startswith("osm:")
