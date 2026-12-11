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

if ORIGIN_RADIUS_MILES < CORRIDOR_MILES:
    raise ImproperlyConfigured("ORIGIN_RADIUS_MILES must be at least CORRIDOR_MILES.")
if INITIAL_FILL_POLICY not in ("TRIP_FUEL", "FULL_TANK"):
    raise ImproperlyConfigured("INITIAL_FILL_POLICY must be TRIP_FUEL or FULL_TANK.")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"

# Dataset inputs. The last three arrive with geocoding; until then they are absent
# and hash as empty files, so adding them later produces a new dataset version.
FUEL_PRICES_PATH = BASE_DIR / "data" / "fuel-prices.csv"
GAZETTEER_PATH = BASE_DIR / "data" / "us_places.csv"
OVERRIDES_PATH = BASE_DIR / "data" / "geocode_overrides.csv"
BOUNDARY_PATH = BASE_DIR / "data" / "us_boundary.geojson"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
