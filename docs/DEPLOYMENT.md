# Deployment and Local Setup

> **Status:** setup, migration, import and test commands have been run successfully. The gazetteer and boundary downloads have too. The API is implemented and its tests pass.

## Versions
Python 3.13 (Django 6.1 supports 3.12+), Django 6.1.4, PostgreSQL 17, Redis 7+. Image tags and Python packages are pinned in Phase 2.

## Environment variables
| Name | Purpose | Local default |
|---|---|---|
| `DJANGO_SECRET_KEY` | Required, never committed | none |
| `DJANGO_DEBUG` | Debug mode | `false` |
| `DJANGO_ALLOWED_HOSTS` | Host allow-list | `localhost,127.0.0.1` |
| `DATABASE_URL` / `REDIS_URL` | Connections | Compose services |
| `OSRM_BASE_URL` | Routing server | `https://router.project-osrm.org` |
| `OSRM_CONNECT_TIMEOUT` / `OSRM_READ_TIMEOUT` | Seconds | `3` / `10` |
| `CORRIDOR_MILES` / `ORIGIN_RADIUS_MILES` | Search distances | `10` / `25` |
| `INITIAL_FILL_POLICY` | `TRIP_FUEL` or `FULL_TANK` | `TRIP_FUEL` |
| `PASS_RECEDE_MILES` | How far the route must move away and back to count as a new visit | `2` |
| `PUBLIC_BASE_URL` | Base for `map_url`; required when debug is off | `http://localhost:8000` (local) |
| `PLAN_CACHE_TTL` | Seconds | `86400` |
| `OSRM_TABLE_MAX_COORDINATES` | Most coordinates in one Table request (4-10000) | `100` |
| `DETOUR_ENABLED` | `true`: road-detour-aware planning; `false`: fixed-route planning | `true` |
| `DETOUR_MAX_CANDIDATES` | Stations evaluated per request (1-500; heuristic shortlist) | `20` |
| `DETOUR_MAX_TABLE_CALLS` | Hard cap on Table requests per plan (1-10) | `3` |
| `DETOUR_MAX_EXTRA_MILES` | A station needing more extra driving is ignored | `15` |
| `DETOUR_ANCHOR_OFFSETS_MILES` | Comma-separated route offsets sampled around each station (each at most 25) | `-2,0,2` |
| `GEOCODE_MIN_CONFIDENCE` | Minimum confidence (0.5-1) for an OSM match to be routable | `0.85` |
| `GEOCODE_CANDIDATE_RADIUS_MILES` | OSM search radius around the station's city | `20` |
| `GEOCODE_EXIT_RADIUS_MILES` | Fuel features this near an exit junction corroborate or infer it | `1.5` |
| `ALLOW_CITY_LEVEL_ROUTING` | `true`: also plan with city-level positions (labelled approximate) | `false` |

None of the new settings is a secret and none needs an API key. Each is validated at startup and rejected with a clear error if out of range. Docker Compose passes them (and `OSRM_BASE_URL`) to the `web` container with these defaults; an existing `.env` needs no change.

`DATABASE_URL` is parsed in settings with the standard library. Startup fails if `ORIGIN_RADIUS_MILES < CORRIDOR_MILES`, or if debug is off and `PUBLIC_BASE_URL` is unset. Deployed environments set it to their public HTTPS URL.

Redis is required for route planning: without it, planning returns 503.

## Setup
```bash
cp .env.example .env        # set a secret key and database password
docker compose up --build -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py load_stations
```
These setup commands act only on the Compose-managed `db` service, which is not published to the host. Never set `DATABASE_URL` to a primary or personal database.

## Upgrading an existing installation
The schema change (`routing/migrations/0002_geocode_provenance.py`) is additive: new nullable or defaulted columns, one widened column, replaced check constraints. Existing stations keep their coordinates and are marked `city_centroid`, not routable. It was tested against the isolated test database, forward and back, with rows present. Back up first (`pg_dump`), then:
```bash
docker compose run --rm web python manage.py migrate
```
Until station geocoding has been run (`docs/LOCAL-VERIFICATION.md`), requests return `NO_ORIGIN_FUEL_PRICE` under the default policy. To keep serving from city-level positions meanwhile, set `ALLOW_CITY_LEVEL_ROUTING=true`; responses then say so. Nothing here deletes data, drops volumes or resets a database.

**Routing server.** Detours need OSRM's Table service. The public demo server is for light use and its table limits are unverified; measure with `scripts/probe_osrm.py`. For real load run your own OSRM (`osrm-routed` with a US extract and `--max-table-size` at least `OSRM_TABLE_MAX_COORDINATES`) and set `OSRM_BASE_URL`.

## Reference data
Run once, then commit the files they write in `data/`.
```bash
docker compose run --rm --no-deps -v "$PWD:/app" web python scripts/fetch_gazetteer.py
docker compose run --rm --no-deps -v "$PWD:/app" web python scripts/fetch_boundary.py
```

## Station geocoding data
Not committed (ODbL-derived, large; ignored by Git and excluded from the Docker context if under `data/raw`): `data/osm_fuel.csv`, `data/osm_junctions.csv`, `data/osm_source.json`. Build them with `scripts/osm_download.sh` and `scripts/osm_extract.py`, then `load_stations`. Details and exact commands: [LOCAL-VERIFICATION.md](LOCAL-VERIFICATION.md). The image bakes in whatever is in `data/` at build time, so rebuild (or mount `data/`) after producing them.

## Tests
`db_test` and the `test` runner belong to the Compose profile `test`. The runner is configured with the `db_test` URL and a separate Redis logical database.
```bash
docker compose --profile test run --rm --build test pytest
docker compose --profile test run --rm test python manage.py makemigrations --check --dry-run
docker compose --profile test run --rm test python manage.py migrate   # trial run, db_test only
```
API: `http://localhost:8000/api/v1/route/`. Compose runs `web`, `db` and `redis` with health checks; only `web` is published.

## Security
No credentials in the repository; debug off by default; non-root container; request size limit; throttling; template auto-escaping and `json_script` for map data; fixed outbound host (user input only supplies validated coordinates). Public deployment would also need TLS, authentication and secure cookie and HSTS settings.

## Free-service limits
OSRM's public server is for light, non-commercial use with no uptime guarantee. OSM tiles require attribution and fair use. Neither is suitable for production load.
