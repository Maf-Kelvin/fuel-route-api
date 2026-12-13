"""Settings for tests and trial migrations: only ever the db_test service."""

from config.guard import ensure_test_database
from config.settings import *  # noqa: F401,F403
from config.settings import DATABASES

ensure_test_database(DATABASES["default"])

# Legacy baseline: the original tests build plans from city-level stations without a
# routing provider's Table service. New tests opt in to the production policy
# explicitly through the `settings` fixture.
ALLOW_CITY_LEVEL_ROUTING = True
DETOUR_ENABLED = False
# Never read real OSM extracts that may sit in data/ during tests.
OSM_FUEL_PATH = BASE_DIR / "data" / "_absent_osm_fuel.csv"  # noqa: F405
OSM_JUNCTIONS_PATH = BASE_DIR / "data" / "_absent_osm_junctions.csv"  # noqa: F405
