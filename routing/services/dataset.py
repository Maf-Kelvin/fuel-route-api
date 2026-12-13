"""Read, validate and aggregate the fuel-price CSV.

Plain Python with no Django or database imports, so the cleaning rules can be
tested on their own. The rules are specified in docs/DATA-INTEGRATION.md.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from routing.services.geocoding import UNRESOLVED, Location

ID_COLUMN = "OPIS Truckstop ID"
REQUIRED_COLUMNS = (
    ID_COLUMN, "Truckstop Name", "Address", "City", "State", "Rack ID", "Retail Price",
)
US_STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
CANADIAN_PROVINCES = frozenset("AB BC MB NB NL NS NT NU ON PE QC SK YT".split())

MIN_PRICE = Decimal("1")
MAX_PRICE = Decimal("15")
PRICE_QUANTUM = Decimal("0.00000001")
MAX_INTEGER = 2_147_483_647  # PostgreSQL integer
MAX_LENGTHS = {"Truckstop Name": 120, "Address": 120, "City": 80}


class DatasetError(Exception):
    """The file as a whole cannot be imported."""


@dataclass(frozen=True)
class Row:
    """One validated input row."""

    line: int
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    rack_id: int
    price: Decimal


@dataclass(frozen=True)
class Station:
    """One eligible US station after merging its rows."""

    opis_id: int
    name: str
    address: str
    city: str
    state: str
    rack_id: int
    price: Decimal
    price_min: Decimal
    price_max: Decimal
    observation_count: int


@dataclass(frozen=True)
class Dataset:
    """Result of reading a file: stations plus a full accounting of its rows."""

    sha256: str
    stations: list[Station]
    rows_read: int
    rows_accepted: int
    rows_excluded_non_us: int
    rejected: list[dict[str, object]]
    exact_duplicate_rows: int
    ids_with_multiple_rows: int
    ids_with_conflicting_prices: int


def _positive_int(value: str, label: str) -> int:
    """Parse a positive integer written with ASCII digits only."""
    if not (value.isascii() and value.isdigit()) or not 0 < int(value) <= MAX_INTEGER:
        raise ValueError(f"{label} is not a positive integer")
    return int(value)


def _price(value: str) -> Decimal:
    """Parse a price from its text, never through binary floating point."""
    try:
        price = Decimal(value)
    except InvalidOperation:
        raise ValueError("price is not a number") from None
    if not price.is_finite() or not MIN_PRICE <= price <= MAX_PRICE:
        raise ValueError(f"price is outside {MIN_PRICE} to {MAX_PRICE}")
    # More places would be rounded silently by the numeric(10,8) column.
    if price != price.quantize(PRICE_QUANTUM):
        raise ValueError("price has more than 8 decimal places")
    return price


def _parse_row(line: int, raw: dict[str, str]) -> Row:
    """Validate one row. Raises ValueError with the rejection reason."""
    values = {column: " ".join(raw[column].split()) for column in REQUIRED_COLUMNS}
    for column, value in values.items():
        if not value:
            raise ValueError(f"empty field: {column}")
    for column, limit in MAX_LENGTHS.items():
        if len(values[column]) > limit:
            raise ValueError(f"{column} is longer than {limit} characters")
    state = values["State"]
    if state not in US_STATES and state not in CANADIAN_PROVINCES:
        raise ValueError(f"unknown state code: {state}")
    return Row(
        line=line,
        opis_id=_positive_int(values[ID_COLUMN], "station ID"),
        name=values["Truckstop Name"],
        address=values["Address"],
        city=values["City"],
        state=state,
        rack_id=_positive_int(values["Rack ID"], "rack ID"),
        price=_price(values["Retail Price"]),
    )


def median_price(prices: list[Decimal]) -> Decimal:
    """Median rounded half-up to 8 places (the column precision)."""
    ordered = sorted(prices)
    middle = len(ordered) // 2
    value = ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2
    return value.quantize(PRICE_QUANTUM, rounding=ROUND_HALF_UP)


def _most_common(values: list):
    """Most frequent value; ties resolve to the smallest, so results are stable."""
    counts = Counter(values)
    return min(counts, key=lambda value: (-counts[value], value))


def _merge(rows: list[Row]) -> Station:
    """Combine all rows of one station ID."""
    prices = [row.price for row in rows]
    first = rows[0]
    return Station(
        opis_id=first.opis_id,
        name=_most_common([row.name for row in rows]),
        address=first.address,
        city=first.city,
        state=first.state,
        rack_id=_most_common([row.rack_id for row in rows]),
        price=median_price(prices),
        price_min=min(prices),
        price_max=max(prices),
        observation_count=len(rows),
    )


def read_dataset(path: Path) -> Dataset:
    """Read a CSV file. Every data row ends in exactly one category."""
    content = Path(path).read_bytes()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise DatasetError(f"file is not valid UTF-8: {error}") from error

    reader = csv.reader(io.StringIO(text, newline=""))
    header = next(reader, [])
    missing = [column for column in REQUIRED_COLUMNS if column not in header]
    if missing:
        raise DatasetError(f"missing required columns: {', '.join(missing)}")

    grouped: dict[int, list[Row]] = defaultdict(list)
    seen: Counter[tuple[str, ...]] = Counter()
    rejected: list[dict[str, object]] = []
    rows_read = excluded = 0

    for fields in reader:
        if not fields:  # a blank line is not a data row
            continue
        rows_read += 1
        seen[tuple(fields)] += 1
        try:
            if len(fields) != len(header):
                raise ValueError("wrong number of fields")
            row = _parse_row(reader.line_num, dict(zip(header, fields)))
        except ValueError as error:
            rejected.append({"line": reader.line_num, "reason": str(error)})
            continue
        if row.state in CANADIAN_PROVINCES:
            excluded += 1
        else:
            grouped[row.opis_id].append(row)

    stations: list[Station] = []
    accepted = multiple = conflicting = 0
    for opis_id, rows in sorted(grouped.items()):
        # One ID at two locations cannot be trusted, so none of its rows is used.
        if len({(row.address, row.city, row.state) for row in rows}) > 1:
            rejected.extend(
                {"line": row.line, "reason": f"station {opis_id} has conflicting locations"}
                for row in rows
            )
            continue
        accepted += len(rows)
        multiple += len(rows) > 1
        conflicting += len({row.price for row in rows}) > 1
        stations.append(_merge(rows))

    return Dataset(
        sha256=hashlib.sha256(content).hexdigest(),
        stations=stations,
        rows_read=rows_read,
        rows_accepted=accepted,
        rows_excluded_non_us=excluded,
        rejected=sorted(rejected, key=lambda item: item["line"]),
        exact_duplicate_rows=sum(count - 1 for count in seen.values()),
        ids_with_multiple_rows=multiple,
        ids_with_conflicting_prices=conflicting,
    )


COVERAGE_CATEGORIES = (
    "override", "osm_high_confidence", "osm_lower_confidence", "inferred_exit",
    "city_level_approximation", "ambiguous", "unresolved",
)


def _category(location: Location) -> str:
    if location.status == "override" and location.precision == "override":
        return "override"
    if location.status == "osm_match":
        return "osm_high_confidence" if location.eligible else "osm_lower_confidence"
    if location.status == "inferred_exit":
        return "inferred_exit"
    if location.status == "ambiguous":
        return "ambiguous"
    if location.status == "unresolved":
        return "unresolved"
    return "city_level_approximation"  # "matched", or a city-keyed override


def coverage_report(dataset: Dataset, found: dict[int, Location]) -> dict[str, object]:
    """Coverage by match category. Only measured counts; nothing is estimated.

    `routing_eligible` is what route planning can use. City-level positions are
    counted separately and are never exact.
    """
    total = len(dataset.stations)
    counts = Counter(_category(found[s.opis_id]) for s in dataset.stations)

    def share(count: int) -> float:
        return round(count / total, 4) if total else 0.0

    eligible = sum(1 for s in dataset.stations if found[s.opis_id].eligible)
    placed = Counter(
        (round(found[s.opis_id].latitude, 5), round(found[s.opis_id].longitude, 5))
        for s in dataset.stations
        if found[s.opis_id].eligible and found[s.opis_id].latitude is not None
    )
    conflicts = sum(1 for s in dataset.stations if "conflict" in found[s.opis_id].detail)
    preserved = sum(1 for s in dataset.stations if found[s.opis_id].detail.get("preserved"))
    forms = Counter(
        "exit" if "EXIT" in s.address.upper() else
        "street_number" if s.address.strip()[:1].isdigit() else "highway_or_other"
        for s in dataset.stations
    )
    return {
        "eligible_unique_stations": total,
        "categories": {
            name: {"count": counts[name], "share": share(counts[name])}
            for name in COVERAGE_CATEGORIES
        },
        "routing_eligible": {"count": eligible, "share": share(eligible)},
        "sources": sorted({found[s.opis_id].source_version for s in dataset.stations} - {""}),
        "duplicate_coordinates_among_eligible": sum(v for v in placed.values() if v > 1),
        "conflicting_claims": conflicts,
        "preserved_previous_coordinates": preserved,
        "address_forms": dict(forms),
        "notes": [
            "osm_* categories are matches to individual OpenStreetMap features, "
            "not street-address geocodes; the source addresses are mostly highway exits.",
            "inferred_exit and city_level_approximation are not exact and not routing-eligible.",
        ],
    }


def build_report(
    dataset: Dataset, locations: dict[int, Location] | None = None
) -> dict[str, object]:
    """Import report. Row counts and station counts are kept apart.

    `locations` maps station ID to geocoding result; a missing ID is unresolved.
    """
    locations = locations or {}
    eligible = len(dataset.stations)
    found = {s.opis_id: locations.get(s.opis_id, UNRESOLVED) for s in dataset.stations}
    unresolved = [
        {"opis_id": s.opis_id, "city": s.city, "state": s.state}
        for s in dataset.stations
        if found[s.opis_id].status == "unresolved"
    ]
    # Counts are mutually exclusive and sum to the eligible stations. Only
    # "matched" counts towards the rate: an ambiguous point may be the wrong town.
    counts = Counter(location.status for location in found.values())
    return {
        "rows": {
            "read": dataset.rows_read,
            "accepted_us": dataset.rows_accepted,
            "excluded_non_us": dataset.rows_excluded_non_us,
            "rejected": len(dataset.rejected),
        },
        "stations": {
            "eligible_us_ids": eligible,
            "matched": counts["matched"],
            "ambiguous": counts["ambiguous"],
            "unresolved": counts["unresolved"],
            "override": counts["override"],  # manually sourced coordinates
            "geocoding_rate": round(counts["matched"] / eligible, 4) if eligible else 0.0,
        },
        "data_quality": {
            "exact_duplicate_rows": dataset.exact_duplicate_rows,
            "ids_with_multiple_rows": dataset.ids_with_multiple_rows,
            "ids_with_conflicting_prices": dataset.ids_with_conflicting_prices,
        },
        "geocoding": coverage_report(dataset, found),
        "rejected_rows": dataset.rejected,
        "unresolved_stations": unresolved,
    }
