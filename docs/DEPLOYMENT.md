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

## Reference data
Run once, then commit the files they write in `data/`.
```bash
docker compose run --rm --no-deps -v "$PWD:/app" web python scripts/fetch_gazetteer.py
docker compose run --rm --no-deps -v "$PWD:/app" web python scripts/fetch_boundary.py
```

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
