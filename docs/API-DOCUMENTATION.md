# API Contract

> **Status:** implemented. Examples are illustrative; a real response is shown in the README. The machine-readable contract is `docs/openapi.yaml`, served at `/api/schema/`.

## Endpoints
| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/route/` | Plan a route and fuel stops |
| GET | `/map/{plan_id}/` | HTML map of a cached plan |
| GET | `/api/schema/` | OpenAPI schema (hand-written, `docs/openapi.yaml`) |

JSON in and out (`application/json`). **No authentication**, a deliberate assessment-only choice; anonymous requests are rate limited (default 30/min).

## Request
```json
{
  "start": "Dallas, TX",
  "finish": "Chicago, IL",
  "vehicle": { "max_range_miles": 500, "mpg": 10 }
}
```

| Field | Rules |
|---|---|
| `start`, `finish` | Required strings, max 100 chars: `"City, ST"` or `"lat,lon"`; contiguous US; must differ |
| `vehicle` | Optional |
| `max_range_miles` | Number, 50 to 1500, default 500 |
| `mpg` | Number, 1 to 150, at most 2 decimal places, default 10 |

`max_range_miles` is rounded to 0.01. Tank capacity is derived (`range / mpg`), so the three values cannot contradict. Unknown fields are rejected. Street addresses are not supported. `City, ST` input is resolved with the same matching rules as the import.

**Endpoint snapping.** The distance between each requested (or geocoded) coordinate and its OSRM-snapped coordinate must not exceed 5 mi. Otherwise the response is `400 VALIDATION_ERROR`, with `details` naming `start`, `finish` or both. A city-centroid geocode can occasionally exceed this; send coordinates on a road instead.

**Zero distance.** Identical resolved coordinates are rejected before routing. A route whose distance rounds to `0.00` mi is rejected after routing. Both return `400 VALIDATION_ERROR`.

## Success: 200
Example under the default `TRIP_FUEL` policy with detours. The numbers were produced by the planner against the test suite's road-network double (a 960-mile route, one station about 7 miles off the route); station names, geometry and the dataset version are abbreviated or illustrative.
```json
{
  "route": {
    "distance_miles": 960.0,
    "duration_seconds": 52200,
    "geometry": {
      "type": "LineString",
      "coordinates": [
        [
          -100.0,
          35.0
        ],
        [
          -83.0,
          35.0
        ]
      ],
      "note": "abbreviated"
    }
  },
  "journey": {
    "main_route_miles": 960.0,
    "detour_miles": 10.4,
    "total_driving_miles": 970.4,
    "legs": [
      {
        "to": "stop 1",
        "miles": 485.2
      },
      {
        "to": "destination",
        "miles": 485.2
      }
    ],
    "geometry": {
      "type": "LineString",
      "coordinates": [
        [
          -100.0,
          35.0
        ],
        [
          -91.6,
          35.0
        ],
        [
          -91.5,
          35.1
        ],
        "…"
      ],
      "note": "abbreviated"
    },
    "geometry_source": "routing_via_route",
    "road_check_miles": 972.26,
    "model_delta_miles": 1.86
  },
  "vehicle": {
    "max_range_miles": 500.0,
    "mpg": 10.0,
    "tank_capacity_gallons": 50.0
  },
  "origin_purchase": {
    "station": {
      "opis_id": 1,
      "name": "Stop 1",
      "address": "Road",
      "city": "Town",
      "state": "TX",
      "latitude": 35.0,
      "longitude": -100.0,
      "geocode": {
        "precision": "override",
        "method": "station_override",
        "confidence": 1.0
      }
    },
    "route_mile": 0.0,
    "offset_miles": 0.0,
    "price_per_gallon": "3.00000000",
    "gallons": "48.520",
    "cost": "145.56"
  },
  "fuel_stops": [
    {
      "sequence": 1,
      "station": {
        "opis_id": 2,
        "name": "Stop 2",
        "address": "Road",
        "city": "Town",
        "state": "TX",
        "latitude": 35.1,
        "longitude": -91.5,
        "geocode": {
          "precision": "osm_point",
          "method": "osm_store_number",
          "confidence": 0.97
        }
      },
      "route_mile": 478.0,
      "offset_miles": 6.91,
      "price_per_gallon": "2.90000000",
      "gallons": "48.520",
      "cost": "140.71",
      "detour": {
        "exit_mile": 478.0,
        "reentry_mile": 482.0,
        "access_miles": 7.2,
        "return_miles": 7.2,
        "extra_miles": 10.4,
        "extra_gallons": "1.040",
        "extra_fuel_cost": "3.02",
        "leg_miles": 485.2,
        "exit_point": [
          -91.6,
          35.0
        ],
        "reentry_point": [
          -91.4,
          35.0
        ]
      }
    }
  ],
  "summary": {
    "purchase_count": 2,
    "en_route_stop_count": 1,
    "total_gallons_purchased": "97.040",
    "total_fuel_cost": "286.27",
    "fuel_remaining_gallons": "0.000",
    "currency": "USD"
  },
  "metadata": {
    "initial_fill_policy": "TRIP_FUEL",
    "dataset_version": "c0ffee",
    "corridor_miles": 10.0,
    "approximations": [
      "road distances to and from each station come from the routing provider's table service; one exit and one re-entry point per station are chosen from a few route anchors, and the vehicle rejoins the main route between stops",
      "only a shortlist of stations is evaluated (see metadata.detour)",
      "origin priced from a nearby station; its departure visit is not offered and access to the first purchase point is not modelled"
    ],
    "degraded": false,
    "optimality": "minimum cost for the evaluated stations and their chosen exit/re-entry points (docs/ALGORITHM.md, part B)",
    "detour": {
      "enabled": true,
      "visits_in_corridor": 1,
      "shortlisted": 1,
      "evaluated": 1,
      "unreachable": 0,
      "over_detour_limit": 0,
      "dropped_for_call_limit": 0,
      "table_calls": 1,
      "table_points_per_call": [
        4
      ],
      "max_extra_miles": 15.0,
      "timing_ms": {
        "candidates": 0.06,
        "detour_evaluation": 0.15,
        "optimization": 0.04,
        "journey_route": 0.08
      }
    },
    "routing_calls": {
      "route": 1,
      "table": 1,
      "via": 1,
      "total": 3
    },
    "cache": "miss"
  },
  "plan_id": "3f9c1a0e7b2d4c58",
  "request_id": "9d41c7aa",
  "map_url": "https://fuel.example.com/map/3f9c1a0e7b2d4c58/"
}
```

`route.distance_miles` is the canonical distance, rounded to 0.01 mi, and is the figure used for fuel consumption and every route mile. `tank_capacity_gallons` is rounded to 3 places for display.

Rounding and totals follow [ALGORITHM.md](ALGORITHM.md#9-numbers-and-rounding): totals are sums of the rounded purchases, so displayed values can differ from the exact identity by a few thousandths of a gallon.

### Field meanings
| Field | Meaning |
|---|---|
| `request_id` | Also returned in the `X-Request-ID` header; a tame caller-supplied `X-Request-ID` (8-64 of `A-Za-z0-9._-`) is echoed, otherwise one is generated. Errors carry the same ID. |
| `route` | The **main** route: what the routing provider returns between start and finish. `distance_miles` is unchanged by detours. |
| `journey` | The modelled drive including detours. `total_driving_miles` = `main_route_miles` + `detour_miles` = the sum of `legs`; fuel consumption uses it. `geometry` is one via-point route through the stops (`geometry_source: "routing_via_route"`); `road_check_miles` is that route's own distance and `model_delta_miles` its difference from the model (informational). When no stop is needed `geometry` is `null` and `geometry_source` is `"main_route"`; if the via-point call fails it is `null`, `"unavailable"`, and `metadata.degraded` is `true` (the plan itself is intact and is cached for 5 minutes only). |
| `fuel_stops[].route_mile` | Where the vehicle **leaves the main route** for that stop (the stop's `detour.exit_mile`), so stops are in driving order. |
| `fuel_stops[].offset_miles` | Straight-line distance from the station to the route. Informational; not the road detour. |
| `fuel_stops[].detour` | `access_miles` (route to station) and `return_miles` (station to route) are separate road distances; `extra_miles` = access + return - (`reentry_mile` - `exit_mile`). `extra_gallons` is the fuel that extra driving burns; `extra_fuel_cost` is those gallons at that stop's price (an attribution: the exact total is in `summary`). `leg_miles` is the distance driven to reach this stop from the previous one. `exit_point` / `reentry_point` are `[lon, lat]`. |
| `station.geocode` | `precision` (`override`, `osm_point`, ...), `method` and `confidence` of the station's coordinate. By default only `override` and `osm_point` appear. With `ALLOW_CITY_LEVEL_ROUTING=true`, `city_centroid` may appear and the plan lists "city-level station positions". |
| `metadata.routing_calls` | Provider calls made **to create this plan**: `route`, `table`, `via`, `total`. A cache hit makes none; the value is not updated. |
| `metadata.detour` | `visits_in_corridor` -> `shortlisted` (at most `DETOUR_MAX_CANDIDATES`) -> `evaluated`; `unreachable` (no road access), `over_detour_limit`, `dropped_for_call_limit`, `table_calls`, `timing_ms`. Read it to see how much of the corridor the optimizer actually saw. |
| `metadata.optimality` | The scope of the optimality guarantee ([ALGORITHM.md](ALGORITHM.md#b8-what-the-guarantee-covers-and-what-it-does-not)). |
| `origin_purchase` | Required object in every success response, never `null` |
| `fuel_stops` | Physical en-route stops only, in driving order. A station visited twice may appear twice, each with its own `route_mile`. The origin station may also appear here on a later visit, with the same `opis_id` as in `origin_purchase` |
| `purchase_count` | Purchase transactions, not unique stations. Always `en_route_stop_count + 1` |
| `en_route_stop_count` | Length of `fuel_stops` (stops, not unique stations) |
| `total_gallons_purchased` | All fuel bought, including the origin |
| `total_fuel_cost` | Cost of all purchases |
| `fuel_remaining_gallons` | `F_end` from the [remaining-fuel identity](ALGORITHM.md#2-definitions) |

Fuel consumed is `distance_miles / mpg`. Clients must not assume `opis_id` is unique across `origin_purchase` and `fuel_stops`.

### Origin purchase approximation
`origin_purchase` is priced using an eligible station within the origin radius. The access detour is not included in route distance or fuel consumption. That station's departure visit is not offered as a separate stop, but a later visit can appear in `fuel_stops` with the same `opis_id`. This can increase cost, or make a trip near the range limit infeasible.

### Effect of the fill policy
The policy is server configuration (`INITIAL_FILL_POLICY`), not a request field.

| 240 mi trip at $3.00 | `TRIP_FUEL` | `FULL_TANK` |
|---|---|---|
| `purchase_count` / `en_route_stop_count` | 1 / 0 | 1 / 0 |
| `total_gallons_purchased` | 24.000 | 50.000 |
| `total_fuel_cost` | 72.00 | 150.00 |
| `fuel_remaining_gallons` | 0.000 | 26.000 |

For the 960 mi example, `FULL_TANK` buys 50 at the origin and 46 en route: 96 gallons, $283.40, none remaining.

Money, prices and gallons are strings to keep decimal precision. The geometry is simplified for display and abbreviated here.

`map_url` is `PUBLIC_BASE_URL` + `/map/{plan_id}/`. It is never built from the request's `Host` header. Local development may use `http://localhost:8000`.

## Errors
Every error, including those from the map endpoint, uses this JSON shape. `details` is always an object.

```json
{ "error": { "code": "VALIDATION_ERROR", "message": "Request validation failed.", "details": { "start": ["Use 'City, ST' or 'lat,lon'."] }, "request_id": "b1d2" } }
```

| Status | Code | When |
|---|---|---|
| 400 | `VALIDATION_ERROR` | Bad body or field |
| 404 | `PLAN_NOT_FOUND` | Redis is reachable and the plan is expired or unknown |
| 422 | `LOCATION_NOT_FOUND`, `UNSUPPORTED_REGION` | Cannot resolve, or outside coverage |
| 422 | `ROUTE_NOT_FOUND` | No drivable route |
| 422 | `NO_ORIGIN_FUEL_PRICE`, `NO_FEASIBLE_FUEL_PLAN` | Fuel network cannot support the trip. Only stations eligible for routing count (see below). With detours, a station that is reachable on the route can be unreachable once its road detour is added. |
| 429 | `RATE_LIMITED` | Client limit |
| 502 | `ROUTING_BAD_RESPONSE` | Malformed provider reply |
| 503 | `ROUTING_UNAVAILABLE` | Provider down or rate limited, or the shared limiter (Redis) is unavailable; includes `Retry-After` |
| 504 | `ROUTING_TIMEOUT` | Provider timed out |
| 503 | `CACHE_UNAVAILABLE` | Map retrieval while Redis is unavailable, or a computed plan cannot be stored |
| 404 | `NOT_FOUND` | Unknown URL |
| 405 | `METHOD_NOT_ALLOWED` | Wrong method |
| 413 | `PAYLOAD_TOO_LARGE` | Body over the size limit |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Not JSON |
| 500 | `INTERNAL_ERROR` | Unexpected failure; no internal details |
| 503 | `STATION_DATA_UNAVAILABLE` | Import not run |

`429` and `503` responses include `Retry-After`. Every response carries `X-Request-ID`, equal to `error.request_id`. Normal validation failures never return 500; an unexpected failure returns `INTERNAL_ERROR` with no internals. If the gap runs to the destination, `next_station_mile` equals the route distance.

### Infeasible journey
```json
{ "error": { "code": "NO_FEASIBLE_FUEL_PLAN", "message": "No station within range on part of the route.", "details": { "gap_start_mile": 612.4, "next_station_mile": 1180.0, "max_range_miles": 500, "detour_candidates_evaluated": 14, "detour_candidates_unreachable": 1, "detour_candidates_over_limit": 3 }, "request_id": "b1d3" } }
```
The three `detour_candidates_*` counts appear when detours are enabled: stations whose road access was evaluated, had no road access, or needed more extra driving than `DETOUR_MAX_EXTRA_MILES`.

### Station eligibility
By default a station is used only if its coordinate is a verified override or a high-confidence individual OpenStreetMap match. Until station data has been geocoded that way (`docs/LOCAL-VERIFICATION.md`), requests fail with `NO_ORIGIN_FUEL_PRICE` rather than planning from city-centre positions. `ALLOW_CITY_LEVEL_ROUTING=true` restores the older behaviour, labelled as approximate.

### Routing failure
```json
{ "error": { "code": "ROUTING_UNAVAILABLE", "message": "The routing service is temporarily unavailable.", "details": {}, "request_id": "b1d4" } }
```

## Performance
A cached plan makes no external call. A miss with detours makes **one route call, one or more table calls (hard cap `DETOUR_MAX_TABLE_CALLS`, default 3) and one via-point route call**. When all shortlisted stations fit one table request (`OSRM_TABLE_MAX_COORDINATES`, default 100, which holds the default 20 stations with 3 anchors each plus their points), that is **3 calls: the top of the "two or three acceptable" range, not the "one ideal"**. If the shortlist needs more table requests the total can reach 5 (route + 3 table + via), which exceeds the target; the cap exists to bound it, and `metadata.routing_calls` and `metadata.detour.dropped_for_call_limit` report what happened. With `DETOUR_ENABLED=false` a miss makes one call. Route and table results are cached, so changing only the vehicle reuses them (one via-point call remains). Transient failures retry up to three attempts, each taking its own rate-limit token. Without Redis, the shared limiter and cache are unavailable, so planning returns 503 rather than calling the provider. Responses include a `Server-Timing` header. Compression is enabled for large geometry. See [PERFORMANCE.md](PERFORMANCE.md).
