"""CSV cleaning rules. Standard library only; no database needed."""

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from routing.services.dataset import DatasetError, build_report, median_price, read_dataset
from routing.services.geocoding import Location

HEADER = "OPIS Truckstop ID,Truckstop Name,Address,City,State,Rack ID,Retail Price\n"
SUPPLIED = Path(__file__).resolve().parent.parent / "data" / "fuel-prices.csv"


def load(body: str, header: str = HEADER):
    """Run the reader on an in-test CSV."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "prices.csv"
        path.write_text(header + body, encoding="utf-8")
        return read_dataset(path)


class ValidationTests(unittest.TestCase):
    """Rejection, exclusion and accounting."""

    def test_missing_column_fails_the_file(self):
        with self.assertRaises(DatasetError):
            load("1,A\n", header="OPIS Truckstop ID,Truckstop Name\n")

    def test_each_rejection_reason(self):
        cases = {
            "1,,Rd,Town,TX,1,3.0": "empty field",
            "0,A,Rd,Town,TX,1,3.0": "station ID",
            "x,A,Rd,Town,TX,1,3.0": "station ID",
            "1,A,Rd,Town,ZZ,1,3.0": "unknown state",
            "1,A,Rd,Town,TX,x,3.0": "rack ID",
            "1,A,Rd,Town,TX,1,abc": "not a number",
            "1,A,Rd,Town,TX,1,NaN": "outside",
            "1,A,Rd,Town,TX,1,0": "outside",
            "1,A,Rd,Town,TX,1,16": "outside",
            "1,A,Rd,Town,TX,1,3.000000001": "8 decimal",
            "1,A,Rd,Town,TX,1": "number of fields",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                data = load(line + "\n")
                self.assertEqual(data.stations, [])
                self.assertIn(reason, data.rejected[0]["reason"])
                self.assertEqual(data.rejected[0]["line"], 2)

    def test_categories_sum_to_rows_read(self):
        data = load(
            "1,A,Rd,Town,TX,1,3.0\n"
            "2,B,Rd,Town,ON,1,3.0\n"
            "3,,Rd,Town,TX,1,3.0\n"
        )
        self.assertEqual(
            (data.rows_accepted, data.rows_excluded_non_us, len(data.rejected)), (1, 1, 1)
        )
        self.assertEqual(data.rows_read, 3)

    def test_conflicting_location_rejects_all_rows_of_the_id(self):
        data = load("1,A,Rd,Town,TX,1,3.0\n1,A,Other,Town,TX,1,3.0\n")
        self.assertEqual(data.stations, [])
        self.assertEqual(len(data.rejected), 2)


class MergeTests(unittest.TestCase):
    """Duplicate and conflicting-price handling."""

    def test_merge_uses_median_extremes_and_common_name(self):
        data = load(
            "1,Zed,Rd, Town ,TX,1,3.0\n"
            "1,Amy,Rd,Town,TX,1,3.2\n"
            "1,Amy,Rd,Town,TX,1,9.0\n"
        )
        station = data.stations[0]
        self.assertEqual(station.price, Decimal("3.2"))
        self.assertEqual((station.price_min, station.price_max), (Decimal("3.0"), Decimal("9.0")))
        self.assertEqual((station.name, station.city, station.observation_count), ("Amy", "Town", 3))

    def test_even_median_rounds_half_up_at_8_places(self):
        self.assertEqual(
            median_price([Decimal("3.00000001"), Decimal("3.00000002")]), Decimal("3.00000002")
        )

    def test_name_tie_is_alphabetical(self):
        data = load("1,Zed,Rd,Town,TX,1,3.0\n1,Amy,Rd,Town,TX,1,3.0\n")
        self.assertEqual(data.stations[0].name, "Amy")
        self.assertEqual(data.exact_duplicate_rows, 0)
        self.assertEqual(data.ids_with_conflicting_prices, 0)


class SuppliedFileTests(unittest.TestCase):
    """The real file must match the figures in the documentation."""

    def test_supplied_file_accounting(self):
        report = build_report(read_dataset(SUPPLIED))
        self.assertEqual(
            report["rows"],
            {"read": 8151, "accepted_us": 7531, "excluded_non_us": 620, "rejected": 0},
        )
        self.assertEqual(report["stations"]["eligible_us_ids"], 6626)
        self.assertEqual(
            report["data_quality"],
            {"exact_duplicate_rows": 26, "ids_with_multiple_rows": 568,
             "ids_with_conflicting_prices": 487},
        )


class GeocodingReportTests(unittest.TestCase):
    """Report classification: only "matched" counts towards the rate."""

    def report(self, **counts: int) -> dict:
        """Report for the supplied stations with the given number of each status."""
        dataset = read_dataset(SUPPLIED)
        statuses = [status for status, count in counts.items() for _ in range(count)]
        self.assertEqual(len(statuses), len(dataset.stations))
        locations = {
            station.opis_id: Location(status)
            for station, status in zip(dataset.stations, statuses)
        }
        return build_report(dataset, locations)

    def test_current_distribution(self):
        report = self.report(matched=6145, ambiguous=461, unresolved=20)
        self.assertEqual(
            report["stations"],
            {"eligible_us_ids": 6626, "matched": 6145, "ambiguous": 461,
             "unresolved": 20, "override": 0, "geocoding_rate": 0.9274},
        )
        self.assertEqual(len(report["unresolved_stations"]), 20)

    def test_statuses_are_exclusive_and_override_is_not_matched(self):
        stations = self.report(matched=6000, ambiguous=600, unresolved=20, override=6)["stations"]
        self.assertEqual(
            sum(stations[k] for k in ("matched", "ambiguous", "unresolved", "override")),
            stations["eligible_us_ids"],
        )
        self.assertEqual(stations["geocoding_rate"], round(6000 / 6626, 4))

    def test_station_without_a_location_is_unresolved(self):
        stations = build_report(read_dataset(SUPPLIED))["stations"]
        self.assertEqual((stations["unresolved"], stations["matched"]), (6626, 0))
        self.assertEqual(stations["geocoding_rate"], 0.0)


if __name__ == "__main__":
    unittest.main()
