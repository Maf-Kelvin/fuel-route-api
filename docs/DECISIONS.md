# Architecture Decision Records

Status of all records: **accepted**.

## 1. Django and DRF
- **Context:** Python and Django are mandatory; one JSON endpoint and one page.
- **Options:** Django+DRF; plain Django views.
- **Decision:** Django 6.1.4, DRF 3.18.
- **Rationale:** Required; DRF gives validation, throttling and consistent errors.
- **Trade-off:** More weight than a micro-framework.
- **Revisit:** Only if the mandate changes.

## 2. OSRM
- **Context:** Free routing, one call.
- **Options:** OSRM public server; openrouteservice (key and quota); self-hosted OSRM.
- **Decision:** OSRM public server behind an interface.
- **Rationale:** No key; returns geometry and distance in one call.
- **Trade-off:** No SLA, 1 request/s, non-commercial use, car profile rather than truck.
- **Revisit:** Production or commercial use: self-host.

## 3. Leaflet and OpenStreetMap
- **Options:** Leaflet; MapLibre; Google Maps.
- **Decision:** Leaflet with OSM tiles.
- **Rationale:** Small, free, keyless; browser JavaScript only.
- **Trade-off:** Raster tiles under a usage policy.
- **Revisit:** Real traffic: a hosted tile provider.

## 4. PostgreSQL
- **Context:** The first brief said SQLite; the newer technology restrictions require PostgreSQL. **The newer rule wins.**
- **Options:** SQLite; PostgreSQL; PostGIS.
- **Decision:** PostgreSQL (15+ is Django 6.1's minimum) via Docker Compose, psycopg 3.
- **Rationale:** Mandated; strong constraints, transactions and advisory locks.
- **Trade-off:** Reviewers need Docker.
- **Revisit:** PostGIS if spatial queries move into the database.

## 5. Offline geocoding
- **Options:** Live geocoding API; offline gazetteer.
- **Decision:** GeoNames offline.
- **Rationale:** No request-time calls; reproducible.
- **Trade-off:** City-level accuracy; no street addresses; attribution required.
- **Revisit:** If exact coordinates or addresses become available.

## 6. Shapely STRtree
- **Options:** Linear scan; STRtree; KD-tree; PostGIS.
- **Decision:** STRtree as coarse filter, then geographic distance.
- **Rationale:** Envelope queries suit route chunks; static data.
- **Trade-off:** Planar, so needs a second pass; held per process.
- **Revisit:** Frequently changing or far larger data.

## 7. Greedy optimizer
- **Options:** Greedy look-ahead; dynamic programming; linear programming.
- **Decision:** Greedy look-ahead (retained).
- **Rationale:** Attains the optimal cost under the stated model ([proof](ALGORITHM.md#6-correctness)); simple and explainable. A brute-force oracle validates the implementation.
- **Trade-off:** Ignores stop and detour costs. A correct optimum can still rest on wrong projections, so matching and optimization are tested together.
- **Revisit:** Per-stop penalties or minimum purchases (use DP).

## 8. Two-layer Redis cache
- **Options:** None; local memory; Redis single layer; Redis two layers.
- **Decision:** Redis, route and plan layers.
- **Rationale:** Shared across workers; vehicle changes reuse routes.
- **Trade-off:** One more service, now required for route planning; map links expire.
- **Revisit:** Permanent shareable links would justify a plan table.

## 9. Starting fuel: `TRIP_FUEL` by default
- **Context:** A forced full tank charges short trips for unused fuel.
- **Options:** `TRIP_FUEL`; `FULL_TANK`.
- **Decision:** `TRIP_FUEL` default; `FULL_TANK` selectable by configuration.
- **Rationale:** Total cost then reflects the trip's fuel.
- **Trade-off:** Assumes an empty tank at a station that may be up to the origin radius away, with the detour uncounted. Its departure visit is not offered as a separate purchase (later visits are), which can raise cost or make a near-range-limit plan infeasible.
- **Revisit:** If the vehicle's real starting fuel becomes an input.

## 10. Rate limiting fails closed
- **Context:** The public server limit applies to all workers together.
- **Options:** Per-process fallback; database-based limiter; refuse.
- **Decision:** Refuse uncached routing when Redis is unavailable.
- **Rationale:** A per-process limiter can exceed the provider limit.
- **Trade-off:** A Redis outage stops route planning.
- **Revisit:** Self-hosted OSRM, or a second globally safe limiter.

## 11. Station visits
- **Context:** Loops and out-and-back routes can visit one station more than once.
- **Options:** Closest point only; merge by route-mile gap (previously 20 mi); split when the route moves away and returns.
- **Decision:** Move-away-and-return, `H = 2` mi. The origin station's departure visit is represented by `origin_purchase`; later visits are candidates.
- **Rationale:** A route-mile gap merges real visits that happen to be close.
- **Trade-off:** `H` is a tuning value. Corridor re-entry is only guaranteed to split visits after moving `H` beyond the corridor; larger winding movements may yield extra candidates.
- **Revisit:** If real routes show spurious repeat stops.

## 12. Dependencies
Django, DRF, psycopg, redis, Shapely, an HTTP client (`requests`), gunicorn, pytest, pytest-django. The OpenAPI description is written by hand (`docs/openapi.yaml`) rather than generated, to avoid a dependency whose Django 6.1 support was not verified. Exact versions are pinned in `requirements.txt` and compatibility-tested in Phase 2.
