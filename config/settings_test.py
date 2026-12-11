"""Settings for tests and trial migrations: only ever the db_test service."""

from config.guard import ensure_test_database
from config.settings import *  # noqa: F401,F403
from config.settings import DATABASES

ensure_test_database(DATABASES["default"])
