"""Offline geocoding and gazetteer reduction. No database or network."""

import tempfile
import unittest
from pathlib import Path

from routing.services.geocoding import Gazetteer, GeocodingError, normalize_name
from scripts.fetch_gazetteer import reduce_dump

PLACES = """geonameid,name,ascii_name,state,latitude,longitude,population
1,Saint Louis,Saint Louis,MO,38.6,-90.2,300000
2,Springfield,Springfield,IL,39.8,-89.6,100000
3,Springfield,Springfield,IL,41.0,-88.0,50
4,Cañon City,Canon City,CO,38.4,-105.2,16000
"""


def load(places: str = PLACES, overrides: str | None = None) -> Gazetteer:
    """Build a gazetteer from in-test files."""
    with tempfile.TemporaryDirectory() as folder:
        gazetteer = Path(folder) / "places.csv"
        gazetteer.write_text(places, encoding="utf-8")
        extra = None
        if overrides is not None:
            extra = Path(folder) / "overrides.csv"
            extra.write_text(overrides, encoding="utf-8")
        return Gazetteer.load(gazetteer, extra)


class MatchingTests(unittest.TestCase):
    def test_normalisation(self):
        self.assertEqual(normalize_name("St. Louis"), "saint louis")
        self.assertEqual(normalize_name("Ft  Worth"), "fort worth")
        self.assertEqual(normalize_name("O'Fallon"), "ofallon")
        self.assertEqual(normalize_name("Cañon City"), "canon city")

    def test_match_and_state_must_agree(self):
        places = load()
        self.assertEqual(places.lookup("St Louis", "MO").status, "matched")
        self.assertEqual(places.lookup("St Louis", "IL").status, "unresolved")
        self.assertIsNone(places.lookup("Nowhere", "MO").latitude)

    def test_spacing_is_ignored_only_when_the_exact_name_fails(self):
        places = load(PLACES + "5,McCalla,McCalla,AL,33.3,-87.0,10\n"
                      "6,Du Bois,Du Bois,PA,41.1,-78.7,10\n"
                      "7,DuBois,DuBois,PA,40.0,-77.0,9000\n"
                      "8,Bois D'Arc,Bois D'Arc,MO,37.2,-93.5,0\n")
        self.assertEqual(places.lookup("Mc Calla", "AL").latitude, 33.3)
        self.assertEqual(places.lookup("Bois D Arc", "MO").status, "matched")
        self.assertEqual(places.lookup("Du Bois", "PA").latitude, 41.1)

    def test_several_places_choose_the_most_populous(self):
        found = load().lookup("Springfield", "IL")
        self.assertEqual((found.status, found.latitude), ("ambiguous", 39.8))

    def test_override_wins_and_needs_a_source(self):
        header = "city,state,latitude,longitude,source\n"
        found = load(overrides=header + "Springfield,IL,40,-89,county map\n")
        self.assertEqual(found.lookup("Springfield", "IL").status, "override")
        with self.assertRaises(GeocodingError):
            load(overrides=header + "Springfield,IL,40,-89,\n")

    def test_absent_file_resolves_nothing(self):
        self.assertEqual(Gazetteer.load(None).lookup("Saint Louis", "MO").status, "unresolved")

    def test_malformed_file_is_rejected(self):
        with self.assertRaises(GeocodingError):
            load("name,state\nA,TX\n")


class ReductionTests(unittest.TestCase):
    def test_only_current_us_populated_places_are_kept(self):
        def line(ident, feature_class, code):
            fields = [ident, "Town", "Town", "", "30.0", "-97.0", feature_class, code,
                      "US", "", "TX", "", "", "", "5", "", "", "", ""]
            return "\t".join(fields) + "\n"

        rows = list(reduce_dump([line("1", "P", "PPL"), line("2", "P", "PPLH"),
                                 line("3", "T", "MT"), "short\n"]))
        self.assertEqual(rows, [("1", "Town", "Town", "TX", "30.0", "-97.0", "5")])


if __name__ == "__main__":
    unittest.main()
