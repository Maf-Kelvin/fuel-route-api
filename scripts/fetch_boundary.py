"""Download the Census US outline and save it as data/us_boundary.geojson.

Run once by a developer. Census cartographic boundary files are public domain.
"""

from __future__ import annotations

import io
import json
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree

SOURCE_URL = "https://www2.census.gov/geo/tiger/GENZ2024/kml/cb_2024_us_nation_5m.zip"
TARGET = Path(__file__).resolve().parent.parent / "data" / "us_boundary.geojson"
KML = "{http://www.opengis.net/kml/2.2}"


def polygons_from_kml(kml: bytes) -> list:
    """Each polygon as [outer ring, hole, ...] of [lon, lat] pairs."""
    polygons = []
    for polygon in ElementTree.fromstring(kml).iter(f"{KML}Polygon"):
        rings = []
        for side in ("outerBoundaryIs", "innerBoundaryIs"):
            for boundary in polygon.findall(f"{KML}{side}"):
                text = boundary.findtext(f"{KML}LinearRing/{KML}coordinates", "")
                rings.append([[float(v) for v in pair.split(",")[:2]] for pair in text.split()])
        if rings:
            polygons.append(rings)
    return polygons


def main() -> None:
    request = urllib.request.Request(SOURCE_URL, headers={"User-Agent": "fuel-route-api"})
    with urllib.request.urlopen(request, timeout=120) as response:
        archive = zipfile.ZipFile(io.BytesIO(response.read()))
    name = next(n for n in archive.namelist() if n.endswith(".kml"))
    polygons = polygons_from_kml(archive.read(name))
    if not polygons:
        raise SystemExit("No polygons found; the file format may have changed.")
    TARGET.write_text(json.dumps(
        {"type": "MultiPolygon", "source": SOURCE_URL, "coordinates": polygons}
    ), encoding="utf-8")
    print(f"Wrote {len(polygons)} polygons to {TARGET.name}")


if __name__ == "__main__":
    main()
