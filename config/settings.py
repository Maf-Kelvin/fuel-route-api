"""Django settings. All deployment values come from environment variables."""

import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent


def _required(name: str) -> str:
    """Read a variable that has no safe default."""
    value = os.environ.get(name)
    if not value:
        raise ImproperlyConfigured(f"Environment variable {name} is required.")
    return value


def _database(url: str) -> dict:
    """Turn a postgres:// URL into Django database settings."""
    parts = urlsplit(url)
    if parts.scheme not in ("postgres", "postgresql"):
        raise ImproperlyConfigured("DATABASE_URL must be a postgres:// URL.")
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": parts.path.lstrip("/"),
        "USER": unquote(parts.username or ""),
        "PASSWORD": unquote(parts.password or ""),
        "HOST": parts.hostname or "",
        "PORT": str(parts.port or 5432),
    }


SECRET_KEY = _required("DJANGO_SECRET_KEY")
DEBUG = os.environ.get("DJANGO_DEBUG", "false").lower() == "true"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "rest_framework",
    "routing",
]
MIDDLEWARE = [
    "routing.request_id.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
]
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {"default": _database(_required("DATABASE_URL"))}
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": _required("REDIS_URL"),
    }
}

# The API is unauthenticated by design, so django.contrib.auth is not installed.
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": [],
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_THROTTLE_RATES": {"anon": "30/min"},
    "EXCEPTION_HANDLER": "routing.errors.exception_handler",
}

TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
}]
# OpenStreetMap tiles require a Referer, which Django's default policy withholds.
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

OSRM_BASE_URL = os.environ.get("OSRM_BASE_URL", "https://router.project-osrm.org")
OSRM_CONNECT_TIMEOUT = float(os.environ.get("OSRM_CONNECT_TIMEOUT", "3"))
OSRM_READ_TIMEOUT = float(os.environ.get("OSRM_READ_TIMEOUT", "10"))
CORRIDOR_MILES = float(os.environ.get("CORRIDOR_MILES", "10"))
ORIGIN_RADIUS_MILES = float(os.environ.get("ORIGIN_RADIUS_MILES", "25"))
PASS_RECEDE_MILES = float(os.environ.get("PASS_RECEDE_MILES", "2"))
INITIAL_FILL_POLICY = os.environ.get("INITIAL_FILL_POLICY", "TRIP_FUEL")
PLAN_CACHE_TTL = int(os.environ.get("PLAN_CACHE_TTL", "86400"))
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL") or (
    "http://localhost:8000" if DEBUG else _required("PUBLIC_BASE_URL")
)



def _number(name: str, default: str, low: float, high: float) -> float:
    """Read a bounded number from the environment, failing loudly at startup."""
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        raise ImproperlyConfigured(f"{name} must be a number.") from None
    if not low <= value <= high:
        raise ImproperlyConfigured(f"{name} must be between {low:g} and {high:g}.")
    return value


def _flag(name: str, default: str) -> bool:
    value = os.environ.get(name, default).strip().lower()
    if value not in ("true", "false"):
        raise ImproperlyConfigured(f"{name} must be true or false.")
    return value == "true"


# Station geocoding (offline OSM). Thresholds are part of the dataset version.
GEOCODE_MIN_CONFIDENCE = _number("GEOCODE_MIN_CONFIDENCE", "0.85", 0.5, 1.0)
GEOCODE_CANDIDATE_RADIUS_MILES = _number("GEOCODE_CANDIDATE_RADIUS_MILES", "20", 1, 100)
GEOCODE_EXIT_RADIUS_MILES = _number("GEOCODE_EXIT_RADIUS_MILES", "1.5", 0.1, 10)
ALLOW_CITY_LEVEL_ROUTING = _flag("ALLOW_CITY_LEVEL_ROUTING", "false")

# Road-network detours (OSRM Table). Hard limits bound external calls per request.
DETOUR_ENABLED = _flag("DETOUR_ENABLED", "true")
DETOUR_MAX_CANDIDATES = int(_number("DETOUR_MAX_CANDIDATES", "20", 1, 500))
DETOUR_MAX_TABLE_CALLS = int(_number("DETOUR_MAX_TABLE_CALLS", "3", 1, 10))
DETOUR_MAX_EXTRA_MILES = _number("DETOUR_MAX_EXTRA_MILES", "15", 0.1, 100)
OSRM_TABLE_MAX_COORDINATES = int(_number("OSRM_TABLE_MAX_COORDINATES", "100", 4, 10000))
try:
    DETOUR_ANCHOR_OFFSETS_MILES = tuple(
        sorted({float(v) for v in
                os.environ.get("DETOUR_ANCHOR_OFFSETS_MILES", "-2,0,2").split(",")})
    )
except ValueError:
    raise ImproperlyConfigured(
        "DETOUR_ANCHOR_OFFSETS_MILES must be comma-separated numbers.") from None
if not DETOUR_ANCHOR_OFFSETS_MILES or any(abs(v) > 25 for v in DETOUR_ANCHOR_OFFSETS_MILES):
    raise ImproperlyConfigured("DETOUR_ANCHOR_OFFSETS_MILES needs 1+ values within 25 miles.")

if ORIGIN_RADIUS_MILES < CORRIDOR_MILES:
    raise ImproperlyConfigured("ORIGIN_RADIUS_MILES must be at least CORRIDOR_MILES.")
if INITIAL_FILL_POLICY not in ("TRIP_FUEL", "FULL_TANK"):
    raise ImproperlyConfigured("INITIAL_FILL_POLICY must be TRIP_FUEL or FULL_TANK.")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

# Dataset inputs. Optional files that are absent hash as empty files, so adding
# them later produces a new dataset version.
FUEL_PRICES_PATH = BASE_DIR / "data" / "fuel-prices.csv"
GAZETTEER_PATH = BASE_DIR / "data" / "us_places.csv"
# Verified manual coordinates keyed by OPIS station ID (replaces city/state overrides).
OVERRIDES_PATH = BASE_DIR / "data" / "geocode_overrides.csv"
# Offline OpenStreetMap extracts produced by scripts/osm_extract.py.
OSM_FUEL_PATH = BASE_DIR / "data" / "osm_fuel.csv"
OSM_JUNCTIONS_PATH = BASE_DIR / "data" / "osm_junctions.csv"
BOUNDARY_PATH = BASE_DIR / "data" / "us_boundary.geojson"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
