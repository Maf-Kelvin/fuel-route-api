"""Extract fuel stations and motorway junctions from an OpenStreetMap file, offline.

    python scripts/osm_extract.py data/raw/us-latest.osm.pbf --out-dir data

Writes data/osm_fuel.csv, data/osm_junctions.csv and data/osm_source.json (source file
hash, extract date, counts, licence). Needs `pip install -r requirements-osm.txt`.
Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright).
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

FUEL_COLUMNS = ["osm_id", "lat", "lon", "name", "brand", "operator", "ref", "branch",
                "city", "state", "street"]
JUNCTION_COLUMNS = ["osm_id", "lat", "lon", "exit_ref", "name", "highways"]
ROUTE = re.compile(r"^(I|US)[ -]?(\d{1,3}[A-Z]?)$")
LICENCE = {
    "licence": "Open Database License (ODbL) 1.0",
    "licence_url": "https://opendatacommons.org/licenses/odbl/1-0/",
    "attribution": "© OpenStreetMap contributors",
    "copyright_url": "https://www.openstreetmap.org/copyright",
}


def normalize_routes(value: str) -> list[str]:
    """'I 44;US 69;OK 69' -> ['I 44', 'US 69'] (only interstates and US routes)."""
    found = []
    for part in (value or "").upper().replace(",", ";").split(";"):
        match = ROUTE.match(part.strip())
        if match:
            found.append(f"{match.group(1)} {match.group(2)}")
    return found


def first(tags, *keys: str) -> str:
    for key in keys:
        value = tags.get(key)
        if value:
            return value.strip()
    return ""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def build_handler(osmium):
    class Handler(osmium.SimpleHandler):
        def __init__(self) -> None:
            super().__init__()
            self.fuel: list[list] = []
            self.junctions: dict[int, dict] = {}

        def _fuel_row(self, prefix: str, ident: int, lat: float, lon: float, tags) -> None:
            self.fuel.append([
                f"{prefix}{ident}", f"{lat:.7f}", f"{lon:.7f}", first(tags, "name"),
                first(tags, "brand"), first(tags, "operator"),
                first(tags, "ref", "ref:store", "store_number", "branch:ref"),
                first(tags, "branch"), first(tags, "addr:city"), first(tags, "addr:state"),
                first(tags, "addr:street"),
            ])

        def node(self, n) -> None:
            if not n.location.valid():
                return
            tags = n.tags
            if tags.get("amenity") == "fuel":
                self._fuel_row("n", n.id, n.location.lat, n.location.lon, tags)
            elif tags.get("highway") == "motorway_junction":
                self.junctions[n.id] = {
                    "lat": n.location.lat, "lon": n.location.lon, "exit_ref": first(tags, "ref"),
                    "name": first(tags, "name", "exit_to"), "highways": set(),
                }

        def way(self, w) -> None:
            tags = w.tags
            if tags.get("amenity") == "fuel":
                points = [(p.location.lat, p.location.lon) for p in w.nodes if p.location.valid()]
                if points:
                    self._fuel_row("w", w.id, sum(p[0] for p in points) / len(points),
                                   sum(p[1] for p in points) / len(points), tags)
            elif tags.get("highway") in ("motorway", "trunk", "motorway_link") and tags.get("ref"):
                routes = normalize_routes(tags["ref"])
                if routes:
                    for ref in w.nodes:
                        junction = self.junctions.get(ref.ref)
                        if junction:
                            junction["highways"].update(routes)

    return Handler()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("source", type=Path, help=".osm.pbf (or .osm) file")
    parser.add_argument("--out-dir", type=Path, default=Path("data"))
    parser.add_argument("--index", default="flex_mem",
                        help="osmium node-location index; use sparse_mmap_array,/tmp/idx for "
                             "a planet-sized file on a small machine")
    args = parser.parse_args(argv)
    try:
        import osmium
    except ImportError:
        print("Install the extractor dependency first: pip install -r requirements-osm.txt",
              file=sys.stderr)
        return 2
    if not args.source.is_file():
        print(f"not found: {args.source}", file=sys.stderr)
        return 2

    handler = build_handler(osmium)
    handler.apply_file(str(args.source), locations=True, idx=args.index)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    fuel_path, junction_path = args.out_dir / "osm_fuel.csv", args.out_dir / "osm_junctions.csv"
    with fuel_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(FUEL_COLUMNS)
        writer.writerows(sorted(handler.fuel, key=lambda r: r[0]))
    with junction_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(JUNCTION_COLUMNS)
        for ident in sorted(handler.junctions):
            j = handler.junctions[ident]
            writer.writerow([f"n{ident}", f"{j['lat']:.7f}", f"{j['lon']:.7f}", j["exit_ref"],
                             j["name"], ";".join(sorted(j["highways"]))])

    header_date = ""
    try:
        header_date = osmium.io.Reader(str(args.source)).header().get(
            "osmosis_replication_timestamp") or ""
    except Exception:  # the header is informational only
        pass
    meta = {
        **LICENCE, "source_file": args.source.name, "source_sha256": sha256_of(args.source),
        "source_bytes": args.source.stat().st_size, "data_timestamp": header_date,
        "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fuel_features": len(handler.fuel), "motorway_junctions": len(handler.junctions),
        "junctions_with_exit_number": sum(1 for j in handler.junctions.values() if j["exit_ref"]),
        "junctions_with_route": sum(1 for j in handler.junctions.values() if j["highways"]),
    }
    (args.out_dir / "osm_source.json").write_text(json.dumps(meta, indent=2) + "\n",
                                                  encoding="utf-8")
    print(json.dumps(meta, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
