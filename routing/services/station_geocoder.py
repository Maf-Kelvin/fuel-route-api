"""Station-level geocoding from offline OpenStreetMap extracts. No Django, no network.

Tier 1 matches a station to an individual OSM fuel feature (brand or name, store
number, city). Tier 2 *infers* a position from a motorway exit number and nearby
OSM fuel features; it is never reported as an exact match and is not eligible for
routing. City-level positions are the last fallback and are labelled as such.
Rules: docs/DATA-INTEGRATION.md, sections 5 to 7.
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from math import cos, radians
from pathlib import Path

from routing.services.geo import MILES_PER_DEGREE, haversine_miles
from routing.services.geocoding import (
    GeocodingError, Gazetteer, Location, StationOverride, normalize_name,
)
from routing.services.versioning import file_sha256

LOGIC_VERSION = "1"  # bump when matching rules change; it invalidates cached results
PROVIDER = "osm-offline"
OSM_FUEL_COLUMNS = ("osm_id", "lat", "lon", "name", "brand", "operator", "ref", "branch",
                    "city", "state", "street")
OSM_JUNCTION_COLUMNS = ("osm_id", "lat", "lon", "exit_ref", "name", "highways")
NAME_THRESHOLD = 0.8
DUPLICATE_MILES = 0.15  # OSM often maps one station as both a node and a way
CELL = 0.25  # degrees, for the grid index
GENERIC = frozenset(
    "travel center centers centre stop stops plaza truck trucks truckstop fuel food mart "
    "store stationstore station gas the of and inc llc co service services".split()
)
STORE_NUMBER = re.compile(r"#\s*0*(\d+)")
EXIT_NUMBER = re.compile(r"\bEXIT\s*0*(\d+[A-Z]?)\b")
HIGHWAY = re.compile(r"\b(I|US)\s*-?\s*(\d{1,3}[A-Z]?)\b")
DIGITS = re.compile(r"\d+")


@dataclass(frozen=True)
class GeocodeConfig:
    """Thresholds that change results; all are part of the cache key."""

    min_confidence: float = 0.85
    candidate_radius_miles: float = 20.0
    exit_radius_miles: float = 1.5


@dataclass(frozen=True)
class OsmFuel:
    osm_id: str
    latitude: float
    longitude: float
    name: str
    brand: str
    operator: str
    ref: str
    branch: str
    city: str
    state: str
    street: str

    @property
    def numbers(self) -> frozenset[str]:
        found = set()
        for text in (self.ref, self.branch, self.name):
            found.update(str(int(n)) for n in DIGITS.findall(text or ""))
        return frozenset(found)


@dataclass(frozen=True)
class OsmJunction:
    osm_id: str
    latitude: float
    longitude: float
    exit_ref: str
    name: str
    highways: frozenset[str]


@dataclass(frozen=True)
class ParsedStation:
    """What can be read from the supplied name and address."""

    name_tokens: tuple[str, ...]
    store_number: str | None
    exit_number: str | None
    highways: frozenset[str]
    normalized_address: str


def clean_tokens(text: str) -> tuple[str, ...]:
    """Name tokens without store numbers, punctuation or generic words."""
    text = STORE_NUMBER.sub(" ", text or "")
    words = normalize_name(text).split()
    kept = [w for w in words if w not in GENERIC and not w.isdigit()]
    return tuple(kept or words)


def normalize_exit(text: str) -> str:
    return text.strip().upper().lstrip("0") or text.strip().upper()


def normalize_highways(text: str) -> frozenset[str]:
    """'I-44 / US 69' -> {'I 44', 'US 69'}. Only interstates and US routes."""
    return frozenset(f"{kind} {number}" for kind, number in HIGHWAY.findall((text or "").upper()))


def parse_station(name: str, address: str, city: str, state: str) -> ParsedStation:
    upper = (address or "").upper()
    store = STORE_NUMBER.search(name or "")
    exit_match = EXIT_NUMBER.search(upper)
    cleaned = " ".join(re.sub(r"[^A-Z0-9/&# -]", " ", upper).split())
    return ParsedStation(
        name_tokens=clean_tokens(name),
        store_number=str(int(store.group(1))) if store else None,
        exit_number=normalize_exit(exit_match.group(1)) if exit_match else None,
        highways=normalize_highways(upper),
        normalized_address=f"{cleaned}, {' '.join(normalize_name(city).split()).upper()}, {state}",
    )


def name_similarity(a: Sequence[str], b: Sequence[str]) -> float:
    """0..1. A shared brand word counts even when one side has extra words."""
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, " ".join(a), " ".join(b)).ratio()
    shared = {t for t in set(a) & set(b) if len(t) >= 3}
    containment = len(set(a) & set(b)) / min(len(set(a)), len(set(b))) if shared else 0.0
    return max(ratio, 0.95 * containment)


def _float(value: str, label: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        raise GeocodingError(f"invalid {label} in OSM extract: {value!r}") from None


class _Grid:
    """Points bucketed in CELL-degree squares for radius queries."""

    def __init__(self) -> None:
        self._cells: dict[tuple[int, int], list] = defaultdict(list)

    def add(self, item, latitude: float, longitude: float) -> None:
        self._cells[(int(latitude // CELL), int(longitude // CELL))].append(item)

    def near(self, latitude: float, longitude: float, miles: float) -> Iterable:
        lat_span = miles / MILES_PER_DEGREE
        lon_span = lat_span / max(cos(radians(latitude)), 0.1)
        for ix in range(int((latitude - lat_span) // CELL), int((latitude + lat_span) // CELL) + 1):
            for iy in range(int((longitude - lon_span) // CELL),
                            int((longitude + lon_span) // CELL) + 1):
                yield from self._cells.get((ix, iy), ())


class OsmData:
    """OSM fuel features and motorway junctions, loaded from the extract CSVs."""

    def __init__(self, fuel: Sequence[OsmFuel] = (), junctions: Sequence[OsmJunction] = (),
                 source_version: str = "") -> None:
        self.fuel, self.junctions, self.source_version = list(fuel), list(junctions), source_version
        self._fuel_grid, self._junction_grid = _Grid(), _Grid()
        self._by_city: dict[tuple[str, str], list[OsmFuel]] = defaultdict(list)
        for item in self.fuel:
            self._fuel_grid.add(item, item.latitude, item.longitude)
            if item.city and item.state:
                self._by_city[(item.state.upper(), normalize_name(item.city))].append(item)
        for item in self.junctions:
            self._junction_grid.add(item, item.latitude, item.longitude)

    def __bool__(self) -> bool:
        return bool(self.fuel)

    @classmethod
    def load(cls, fuel_path: Path | None, junction_path: Path | None) -> "OsmData":
        """Read the extracts. Absent fuel file means no OSM tier (not an error)."""
        if not fuel_path or not Path(fuel_path).is_file():
            return cls()
        fuel = [OsmFuel(r["osm_id"], _float(r["lat"], "lat"), _float(r["lon"], "lon"),
                        r["name"], r["brand"], r["operator"], r["ref"], r["branch"],
                        r["city"], r["state"], r["street"])
                for r in _rows(fuel_path, OSM_FUEL_COLUMNS)]
        junctions = []
        if junction_path and Path(junction_path).is_file():
            junctions = [OsmJunction(r["osm_id"], _float(r["lat"], "lat"), _float(r["lon"], "lon"),
                                     normalize_exit(r["exit_ref"]), r["name"],
                                     normalize_highways(r["highways"].replace(";", " ; ")))
                         for r in _rows(junction_path, OSM_JUNCTION_COLUMNS)
                         if r["exit_ref"].strip()]
        digest = hashlib.sha256(
            (file_sha256(fuel_path) + file_sha256(junction_path)).encode()
        ).hexdigest()
        return cls(fuel, junctions, f"osm:{digest[:16]}")

    def candidates(self, state: str, city: str, anchor: tuple[float, float] | None,
                   radius: float) -> list[OsmFuel]:
        """Fuel features near the anchor or mapped in the station's own city."""
        found: dict[str, OsmFuel] = {}
        if anchor:
            for item in self._fuel_grid.near(anchor[0], anchor[1], radius):
                if haversine_miles((anchor[1], anchor[0]),
                                   (item.longitude, item.latitude)) <= radius:
                    found[item.osm_id] = item
        for item in self._by_city.get((state.upper(), normalize_name(city)), ()):
            found[item.osm_id] = item
        return [item for item in found.values() if item.state in ("", state.upper())]

    def junctions_near(self, latitude: float, longitude: float, miles: float) -> list[OsmJunction]:
        return [j for j in self._junction_grid.near(latitude, longitude, miles)
                if haversine_miles((longitude, latitude), (j.longitude, j.latitude)) <= miles]

    def fuel_near(self, latitude: float, longitude: float, miles: float) -> list[OsmFuel]:
        return [f for f in self._fuel_grid.near(latitude, longitude, miles)
                if haversine_miles((longitude, latitude), (f.longitude, f.latitude)) <= miles]


def _rows(path: Path, columns: tuple[str, ...]) -> Iterable[dict[str, str]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        missing = [c for c in columns if c not in (reader.fieldnames or [])]
        if missing:
            raise GeocodingError(f"{Path(path).name} is missing columns: {', '.join(missing)}")
        yield from reader


def _dedupe(items: list[OsmFuel]) -> list[OsmFuel]:
    """Merge features of one station mapped twice (node and building outline)."""
    kept: list[OsmFuel] = []
    for item in sorted(items, key=lambda i: i.osm_id):
        if not any(
            haversine_miles((k.longitude, k.latitude), (item.longitude, item.latitude))
            <= DUPLICATE_MILES for k in kept
        ):
            kept.append(item)
    return kept


def _rank(location: Location) -> int:
    """Higher is a stronger coordinate; used to protect good data on re-import."""
    if location.status == "override":
        return 5
    if location.status == "osm_match" and location.eligible:
        return 4
    if location.status == "osm_match":
        return 3
    if location.precision == "exit_inferred":
        return 2
    return 1 if location.precision == "city_centroid" else 0


@dataclass
class GeocodeResults(dict):
    """station ID -> Location, plus what happened while computing it."""

    stats: dict = field(default_factory=dict)


class StationGeocoder:
    """Locate stations: override, then Tier 1, then Tier 2, then the city fallback."""

    def __init__(self, gazetteer: Gazetteer, overrides: Mapping[int, StationOverride],
                 osm: OsmData, config: GeocodeConfig = GeocodeConfig(),
                 gazetteer_hash: str = "") -> None:
        self.gazetteer, self.overrides, self.osm, self.config = gazetteer, overrides, osm, config
        self._gazetteer_hash = gazetteer_hash
        self.source_version = osm.source_version

    @property
    def fingerprint(self) -> str:
        """Everything except the stations that can change a result."""
        payload = {"logic": LOGIC_VERSION, "osm": self.osm.source_version,
                   "gazetteer": self._gazetteer_hash, "config": vars(self.config)}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    @staticmethod
    def _identity(station) -> list:
        return [station.opis_id, station.name, station.address, station.city, station.state]

    def _key(self, station, population: str) -> str:
        override = self.overrides.get(station.opis_id)
        payload = [self.fingerprint, population, self._identity(station),
                   [override.latitude, override.longitude, override.source, override.verified_by]
                   if override else None]
        return hashlib.sha256(json.dumps(payload).encode()).hexdigest()

    # -- single station -------------------------------------------------------

    def _tier1(self, station, parsed: ParsedStation, anchor,
               anchor_ambiguous: bool) -> Location | None:
        config = self.config
        pool = _dedupe(self.osm.candidates(station.state, station.city, anchor,
                                           config.candidate_radius_miles))
        qualified: list[tuple[float, float, float, OsmFuel, list[str]]] = []
        city_key = normalize_name(station.city)
        for fuel in pool:
            if parsed.store_number and fuel.numbers and parsed.store_number not in fuel.numbers:
                continue  # a different store number is evidence against
            similarity = max(
                (name_similarity(parsed.name_tokens, clean_tokens(text))
                 for text in (fuel.name, fuel.brand, fuel.operator) if text), default=0.0)
            if similarity < NAME_THRESHOLD:
                continue
            distance = (haversine_miles((anchor[1], anchor[0]), (fuel.longitude, fuel.latitude))
                        if anchor else 999.0)
            evidence = ["name"]
            number = bool(parsed.store_number and parsed.store_number in fuel.numbers)
            city = bool(fuel.city) and normalize_name(fuel.city) == city_key
            exit_ok = bool(parsed.exit_number) and self._near_exit(fuel, parsed)
            confidence = 0.0
            if number:
                confidence, evidence = 0.97, evidence + ["store_number"]
            elif city:
                confidence, evidence = 0.90, evidence + ["city"]
            elif exit_ok and not anchor_ambiguous:
                confidence, evidence = 0.88, evidence + ["exit_junction"]
            elif anchor and not anchor_ambiguous and distance <= 8.0:
                confidence, evidence = 0.70, evidence + ["near_city_centre"]
            if confidence:
                if exit_ok and "exit_junction" not in evidence:
                    evidence.append("exit_junction")
                qualified.append((confidence, similarity, -distance, fuel, evidence))
        if not qualified:
            return None
        top = max(q[0] for q in qualified)
        best = sorted((q for q in qualified if q[0] == top),
                      key=lambda q: (-q[1], -q[2], q[3].osm_id))
        distinct = _dedupe([q[3] for q in best])
        confidence, similarity, neg_distance, fuel, evidence = best[0]
        detail = {"osm_id": fuel.osm_id, "osm_name": fuel.name or fuel.brand, "evidence": evidence,
                  "name_similarity": round(similarity, 3),
                  "distance_to_city_miles": (None if neg_distance == -999.0
                                             else round(-neg_distance, 2)),
                  "candidates": len(distinct)}
        if len(distinct) > 1:
            detail["candidate_ids"] = [d.osm_id for d in distinct][:10]
            return Location("ambiguous", fuel.latitude, fuel.longitude, "osm_point",
                            "osm_name_match", PROVIDER, confidence, False, detail)
        return Location("osm_match", fuel.latitude, fuel.longitude, "osm_point",
                        "osm_store_number" if "store_number" in evidence else "osm_name_match",
                        PROVIDER, confidence, confidence >= self.config.min_confidence, detail)

    def _near_exit(self, fuel: OsmFuel, parsed: ParsedStation) -> bool:
        for junction in self.osm.junctions_near(fuel.latitude, fuel.longitude,
                                                self.config.exit_radius_miles):
            if junction.exit_ref == parsed.exit_number and (
                not parsed.highways or not junction.highways or parsed.highways & junction.highways
            ):
                return True
        return False

    def _tier2(self, station, parsed: ParsedStation, anchor) -> Location | None:
        """Inference from the exit number. Never eligible, never 'exact'."""
        if not (parsed.exit_number and anchor and self.osm.junctions):
            return None
        radius = self.config.candidate_radius_miles
        matches = [j for j in self.osm.junctions_near(anchor[0], anchor[1], radius)
                   if j.exit_ref == parsed.exit_number
                   and (not parsed.highways or not j.highways or parsed.highways & j.highways)]
        if not matches:
            return None
        clusters: list[list[OsmJunction]] = []
        for junction in sorted(matches, key=lambda j: j.osm_id):  # interchanges have many nodes
            for cluster in clusters:
                if haversine_miles((cluster[0].longitude, cluster[0].latitude),
                                   (junction.longitude, junction.latitude)) <= 1.0:
                    cluster.append(junction)
                    break
            else:
                clusters.append([junction])

        def centre(cluster):
            return (sum(j.latitude for j in cluster) / len(cluster),
                    sum(j.longitude for j in cluster) / len(cluster))

        ordered = sorted(clusters, key=lambda c: haversine_miles(
            (anchor[1], anchor[0]), (centre(c)[1], centre(c)[0])))
        lat, lon = centre(ordered[0])
        detail = {"junction_ids": [j.osm_id for j in ordered[0]][:6],
                  "junction_clusters": len(clusters)}
        if len(clusters) > 1:
            return Location("ambiguous", lat, lon, "exit_inferred", "exit_junction", PROVIDER,
                            0.3, False, detail)
        nearby = _dedupe(self.osm.fuel_near(lat, lon, self.config.exit_radius_miles))
        scored = sorted(
            ((max((name_similarity(parsed.name_tokens, clean_tokens(t))
                   for t in (f.name, f.brand, f.operator) if t), default=0.0),
              -haversine_miles((lon, lat), (f.longitude, f.latitude)), f.osm_id, f)
             for f in nearby), key=lambda s: (-s[0], -s[1], s[2]))
        if scored:
            similarity, _, _, fuel = scored[0]
            detail.update({"osm_id": fuel.osm_id, "name_similarity": round(similarity, 3),
                           "fuel_features_near_exit": len(nearby)})
            confidence = 0.6 if similarity >= NAME_THRESHOLD else 0.45
            return Location("inferred_exit", fuel.latitude, fuel.longitude, "exit_inferred",
                            "exit_inference", PROVIDER, confidence, False, detail)
        return Location("inferred_exit", lat, lon, "exit_inferred", "exit_junction", PROVIDER,
                        0.3, False, detail)

    def locate(self, station) -> Location:
        """Result for one station before cross-station conflict checks."""
        parsed = parse_station(station.name, station.address, station.city, station.state)
        override = self.overrides.get(station.opis_id)
        if override:
            return Location(
                "override", override.latitude, override.longitude, "override", "station_override",
                "manual", 1.0, True,
                {"source": override.source, "verified_by": override.verified_by},
                normalized_address=parsed.normalized_address)
        city = self.gazetteer.lookup(station.city, station.state)
        anchor = (city.latitude, city.longitude) if city.latitude is not None else None
        result = None
        if self.osm:
            result = (self._tier1(station, parsed, anchor, city.status == "ambiguous")
                      or self._tier2(station, parsed, anchor))
        if result is None:
            result = Location(city.status, city.latitude, city.longitude, normalized_address="")
        return _with(result, normalized_address=parsed.normalized_address,
                     source_version=self.source_version)

    # -- all stations -----------------------------------------------------------

    def locate_all(self, stations: Sequence, previous: Mapping[int, Location] | None = None,
                   preserve: bool = True) -> GeocodeResults:
        """Locate every station, reusing cached results and protecting good data.

        A cached result is reused when the station's key (its identity, the whole
        station population, the OSM and gazetteer inputs, the thresholds, the
        matching-logic version and its override row) is unchanged. When a fresh
        result is weaker than a stored eligible OSM match, the stored one is kept
        and marked `preserved`.
        """
        previous = previous or {}
        population = hashlib.sha256(json.dumps(
            sorted(self._identity(s) for s in stations)).encode()).hexdigest()
        results = GeocodeResults()
        stats: Counter = Counter()
        fresh: dict[int, Location] = {}
        for station in stations:
            key = self._key(station, population)
            old = previous.get(station.opis_id)
            if old is not None and old.input_hash == key:
                results[station.opis_id] = old
                stats["cache_hit"] += 1
            else:
                fresh[station.opis_id] = _with(self.locate(station), input_hash=key)
                stats["computed"] += 1
        self._resolve_conflicts(results, fresh, stats)
        for ident, location in fresh.items():
            old = previous.get(ident)
            if (preserve and old is not None and old.status == "osm_match" and old.eligible
                    # a policy that was tightened since must not be defeated by an old match
                    and (old.confidence or 0) >= self.config.min_confidence
                    and _rank(location) < _rank(old)):
                detail = {**old.detail, "preserved": True,
                          "preserved_reason":
                              f"new result was {location.status}/{location.precision}"}
                location = _with(old, detail=detail, input_hash=location.input_hash)
                stats["preserved_previous"] += 1
            results[ident] = location
        results.stats = dict(stats)
        return results

    def _resolve_conflicts(self, kept: Mapping[int, Location], fresh: dict[int, Location],
                           stats: Counter) -> None:
        """Two stations may not claim one OSM feature unless a store number decides."""
        claims: dict[str, list[int]] = defaultdict(list)
        for ident, location in list(kept.items()) + list(fresh.items()):
            if location.status == "osm_match" and location.eligible:
                claims[location.detail.get("osm_id", "")].append(ident)
        for osm_id, ids in claims.items():
            if len(ids) < 2:
                continue
            by_number = [i for i in ids if "store_number" in (
                (fresh.get(i) or kept[i]).detail.get("evidence", []))]
            winner = by_number[0] if len(by_number) == 1 else None
            for ident in ids:
                if ident == winner or ident not in fresh:
                    continue
                location = fresh[ident]
                fresh[ident] = _with(location, status="ambiguous", eligible=False,
                                     detail={**location.detail, "conflict": f"{len(ids)} stations "
                                             f"claim OSM feature {osm_id}"})
                stats["conflicts"] += 1


def _with(location: Location, **changes) -> Location:
    values = {f: getattr(location, f) for f in location.__dataclass_fields__}
    values.update(changes)
    return Location(**values)
