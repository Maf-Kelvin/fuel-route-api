# Fuel Route Optimization API

A Django REST API. Give it a start and a finish in the contiguous US. It returns the driving route, the cheapest places to buy fuel along it for a 500-mile-range vehicle, a Leaflet map, and the total fuel cost at 10 MPG.

* **Road-detour aware.** Each candidate station's real road access (leave the route, reach the station, rejoin) comes from OSRM's Table service and counts in distance, fuel and cost. A new journey makes **typically 3 provider calls** (route, one table request, one via-point route), up to 5 in the worst case, none for repeats (Redis cache); every response reports its actual count. `DETOUR_ENABLED=false` returns to one call and ignores detours.
* **Station positions come from offline OpenStreetMap data**, with provenance for every coordinate; only verified overrides and high-confidence matches are used by default ([policy](docs/DATA-INTEGRATION.md#5-station-geocoding)). **Station geocoding has not been run on real OSM data yet**, so match rates are unmeasured ([how to run it](docs/LOCAL-VERIFICATION.md)).
* **Exact for what it evaluates:** a dynamic program, validated against an independent exhaustive oracle, is minimum-cost for the shortlisted stations under the documented model. It is not a global optimum over every possible drive ([scope and proof](docs/ALGORITHM.md#part-b-detour-aware-optimization)). The original fixed-route greedy algorithm and its [proof](docs/ALGORITHM.md#6-correctness) remain for `DETOUR_ENABLED=false`.

Python 3.13 · Django 6.1.4 · Django REST Framework · PostgreSQL · Redis · Docker Compose · Shapely · OSRM · Leaflet / OpenStreetMap · pytest

## Run it

Requires Docker, `python3` and `openssl` (both are on macOS). Open a terminal in the project folder (use your own path if it differs):

```bash
cd /Users/kelvinmafiana/Downloads/Ena/fuel-route-api
```

**1. Create the settings file**

```bash
cp .env.example .env
```

**2. Generate the two secrets.** Run each command once and copy its output.

A password for PostgreSQL (letters and digits only, because it is placed inside a URL):

```bash
openssl rand -hex 24
```

A Django secret key:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"
```

**3. Paste them into `.env`**, so the lines read:

```
DJANGO_SECRET_KEY=<the secret key>
POSTGRES_PASSWORD=<the password>
```

Keep `.env` private; it is already in `.gitignore`. The database password is fixed when the database is first created. If you change `POSTGRES_PASSWORD` later, run `docker compose down -v` first (this deletes the stored stations; the import below restores them).

**4. Start everything**

```bash
docker compose up --build -d
docker compose exec web python manage.py migrate
docker compose exec web python manage.py load_stations
```

Station and place data (`data/`) is committed, so nothing needs downloading. To rebuild it, see [Deployment](docs/DEPLOYMENT.md#reference-data).

**5. Try it**

```bash
curl -s -X POST localhost:8000/api/v1/route/ -H "Content-Type: application/json" -d '{"start": "Dallas, TX", "finish": "Chicago, IL"}'
```

Open the `map_url` from the response in a browser (plans are kept for 24 hours). A Postman collection is in `postman/`, and the OpenAPI description is at `/api/schema/` ([`docs/openapi.yaml`](docs/openapi.yaml)).

## API

`POST /api/v1/route/`

```json
{"start": "Dallas, TX", "finish": "Chicago, IL", "vehicle": {"max_range_miles": 500, "mpg": 10}}
```

`start` and `finish` are `City, ST` or `lat,lon`. `vehicle` is optional.

The response below is **from the earlier fixed-route version** (city-level positions, no `journey` or `detour` fields); a current detour-aware example is in the [API contract](docs/API-DOCUMENTATION.md). It is shown for the shape of the fields that remain, with the route geometry and four stops removed:

```json
{
  "route": {"distance_miles": 971.26, "duration_seconds": 61847, "geometry": {"type": "LineString", "coordinates": ["..."]}},
  "origin_purchase": {
    "station": {"opis_id": 63669, "name": "One9 #1248", "city": "Wilmer", "state": "TX"},
    "route_mile": 0.0, "price_per_gallon": "2.75566666", "gallons": "50.000", "cost": "137.78"
  },
  "fuel_stops": [
    {"sequence": 1, "station": {"opis_id": 68213, "name": "CADOO MILLS", "city": "Caddo Mills", "state": "TX"},
     "route_mile": 47.01, "price_per_gallon": "2.80066666", "gallons": "4.701", "cost": "13.17"},
    "... 4 more ..."
  ],
  "summary": {"purchase_count": 6, "en_route_stop_count": 5, "total_gallons_purchased": "97.126",
              "total_fuel_cost": "274.95", "fuel_remaining_gallons": "0.000", "currency": "USD"},
  "map_url": "http://localhost:8000/map/052674942a10e2bf/",
  "metadata": {"initial_fill_policy": "TRIP_FUEL", "cache": "miss"}
}
```

* `origin_purchase` is the fuel bought before leaving. It is always present and counted in the totals, but it is not a stop.
* `fuel_stops` are the physical stops along the way, in route order.
* Money and gallons are strings, to keep decimal precision.
* Errors share one shape: `{"error": {"code", "message", "details", "request_id"}}`. See the [API contract](docs/API-DOCUMENTATION.md).

## How it works

1. **Locate** both endpoints offline: a GeoNames place file for `City, ST`, and a Census outline to check coordinates.
2. **Route** with one OSRM call (cached for 24 hours; retries are bounded and every attempt takes a shared rate-limit token).
3. **Match** stations: find where the route passes within 10 miles of each routable station and give each visit a route mile.
4. **Shortlist and measure detours:** keep at most 20 visits spread along the route, cheapest first, and get road distances from route anchors to each station and back in one batched OSRM Table request.
5. **Optimize** exactly over the shortlist: a dynamic program over legs (`b_i + route + a_j`) and fuel with dominance pruning.
6. **Draw the drive:** one via-point route through the chosen stops gives the map geometry and a distance check.
7. **Price** the plan in exact integer and decimal arithmetic, rounding only for display.

## Project structure

```
fuel-route-api/
├── manage.py
├── Dockerfile, docker-compose.yml     app, database, Redis; test services under the "test" profile
├── requirements.txt                   runtime dependencies
├── requirements-dev.txt               adds pytest and pytest-django
├── pytest.ini
├── .env.example                       copy to .env (never commit .env)
├── config/
│   ├── settings.py                    all settings, read from environment variables
│   ├── settings_test.py               test settings; refuses any database but db_test
│   ├── guard.py                       the check behind that refusal
│   ├── urls.py, wsgi.py, asgi.py
├── routing/
│   ├── models.py                      FuelStation, ImportRun
│   ├── migrations/0001_initial.py
│   ├── views.py                       route endpoint, map page, OpenAPI schema
│   ├── serializers.py                 request validation
│   ├── errors.py                      the single error format
│   ├── management/commands/
│   │   └── load_stations.py           CSV import command
│   └── services/
│       ├── planner.py                 the use case: locate, route, match, optimize, price
│       ├── factory.py                 connects the planner to Django, cache and settings
│       ├── osrm.py                    the one external call: retries, rate limit
│       ├── locations.py               "City, ST" / coordinates, US boundary check
│       ├── geocoding.py               offline place lookup
│       ├── route_processor.py         route miles from OSRM geometry
│       ├── station_index.py           Shapely STRtree over stations
│       ├── station_match.py           finds where the route passes each station
│       ├── visits.py                  splits passes into separate visits
│       ├── optimizer.py               the fuel algorithm (no Django)
│       ├── pricing.py                 exact gallons and dollars, rounded for display
│       ├── dataset.py                 CSV reading, validation, merging
│       ├── importer.py                atomic, repeatable, audited import
│       ├── versioning.py              dataset version hash
│       └── geo.py                     distance helper
├── templates/routing/map.html         Leaflet map page
├── data/
│   ├── fuel-prices.csv                the supplied price file (unchanged)
│   ├── us_places.csv, us_places.meta.json    GeoNames places (from scripts/fetch_gazetteer.py)
│   └── us_boundary.geojson            Census US outline (from scripts/fetch_boundary.py)
├── scripts/
│   ├── fetch_gazetteer.py, fetch_boundary.py    one-off data downloads
│   └── benchmark.py                   timing against a running instance
├── postman/fuel-route-api.postman_collection.json
├── docs/                              architecture, algorithm and proof, API, openapi.yaml,
│                                      database, data import, performance, decisions,
│                                      testing, deployment, Loom script
└── tests/                             83 original + 1,276 new tests, incl. two exhaustive oracles
```

## Assumptions and limitations

These are deliberate and documented; none is hidden.

* **Starting fuel:** the vehicle starts empty at a nearby station (the cheapest within 25 miles of the start) and buys only what the trip needs. The detour to it is not counted. `INITIAL_FILL_POLICY=FULL_TANK` buys a full tank instead.
* **Station positions.** The CSV has no coordinates and 99.9% of its addresses are highway exits, so street geocoding is not possible. Positions come from offline OSM matching; city centres are labelled `city_centroid` and **not used by default** (`ALLOW_CITY_LEVEL_ROUTING`). Until OSM geocoding is run, a fresh install plans nothing under the default policy. Coverage will be below 100% and is reported by `manage.py geocoding_report`.
* **Detours:** one exit and one re-entry point per station (from a few route anchors), the vehicle rejoins the main route between stops, and only a shortlist of stations is evaluated, so the result is optimal for that model, not for every possible drive. Costs and prices are static.
* **Earlier measurement, city-level only:** 6,145 of 6,626 stations matched a single town; 461 had several same-named towns and 20 none. This says nothing about station-level accuracy (92.74% matched a city, not a station).
* **The cost-optimal plan can include small top-ups** (for example 1.3 gallons at one stop). There is no minimum purchase.
* **Public OSRM** is for light, non-commercial use, with no uptime guarantee, and uses a car profile. Routes can cross into Canada, where the data has no stations.
* **Redis is required for planning.** Without it the API returns `503` rather than risk exceeding the provider's rate limit.
* **No authentication**, by assessment design. Requests are limited to 30 per minute per client.
* **Prices are undated.** Stations with several prices use the median.

## Tests

All tests run against a separate scratch database (`db_test`), never the application database:

```bash
docker compose --profile test run --rm --build test pytest
```

The original 83 tests pass unmodified; the full suite is 1,359 tests (see [Testing](docs/TESTING.md) for what ran where; the last run was in a sandbox against a scratch Postgres/Redis, not in Docker). They cover the import, station geocoding, both optimizers (each against an independent exhaustive oracle), visit matching, the OSRM client including Table, detour evaluation, the planner and the HTTP API. The optimizers' proofs are hand-written and have not been machine-checked; the oracle comparisons are the independent evidence.

To measure speed against a running instance (it takes about a minute and stays under the API's request limit):

```bash
cd /Users/kelvinmafiana/Downloads/Ena/fuel-route-api
python3 scripts/benchmark.py
```

## Data sources and attribution

Station positions use OpenStreetMap data, © OpenStreetMap contributors, available under the [ODbL](https://www.openstreetmap.org/copyright). Place names use GeoNames (CC BY 4.0) and the US boundary comes from the Census Bureau. Map tiles are from OpenStreetMap. Routing uses OSRM.

## Documentation

[Local verification (commands to run)](docs/LOCAL-VERIFICATION.md) · [Architecture](docs/ARCHITECTURE.md) · [Algorithm and proof](docs/ALGORITHM.md) · [API](docs/API-DOCUMENTATION.md) · [Database](docs/DATABASE.md) · [Data import](docs/DATA-INTEGRATION.md) · [Performance](docs/PERFORMANCE.md) · [Decisions](docs/DECISIONS.md) · [Testing](docs/TESTING.md) · [Deployment](docs/DEPLOYMENT.md) · [Loom script](docs/LOOM-SCRIPT.md)

Map data © OpenStreetMap contributors. Place data from [GeoNames](https://www.geonames.org) (CC BY 4.0). Boundary data from the US Census Bureau.