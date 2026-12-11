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
Example under the default `TRIP_FUEL` policy:
```json
{
  "plan_id": "3f9c1a0e7b2d4c58",
  "route": {
    "distance_miles": 960.0,
    "duration_seconds": 52200,
    "geometry": { "type": "LineString", "coordinates": [[-96.80, 32.78], [-87.63, 41.88]] }
  },
  "vehicle": { "max_range_miles": 500, "mpg": 10, "tank_capacity_gallons": 50 },
  "origin_purchase": {
    "station": { "opis_id": 1, "name": "Example Origin Stop", "address": "I-35, EXIT 1", "city": "Dallas", "state": "TX", "latitude": 32.78, "longitude": -96.80 },
    "route_mile": 0.0, "offset_miles": 2.1,
    "price_per_gallon": "3.00000000", "gallons": "48.000", "cost": "144.00"
  },
  "fuel_stops": [
    {
      "sequence": 1,
      "station": { "opis_id": 2, "name": "Example Highway Stop", "address": "I-44, EXIT 2", "city": "Example", "state": "MO", "latitude": 37.2, "longitude": -93.3 },
      "route_mile": 480.0, "offset_miles": 1.4,
      "price_per_gallon": "2.90000000", "gallons": "48.000", "cost": "139.20"
    }
  ],
  "summary": {
    "purchase_count": 2,
    "en_route_stop_count": 1,
    "total_gallons_purchased": "96.000",
    "total_fuel_cost": "283.20",
    "fuel_remaining_gallons": "0.000",
    "currency": "USD"
  },
  "map_url": "https://fuel.example.com/map/3f9c1a0e7b2d4c58/",
  "metadata": {
    "initial_fill_policy": "TRIP_FUEL",
    "dataset_version": "c0ffee",
    "corridor_miles": 10,
    "cache": "miss",
    "approximations": ["city-level station positions", "detours excluded", "origin priced from a nearby station; its departure visit is not offered"]
  }
}
```

`route.distance_miles` is the canonical distance, rounded to 0.01 mi, and is the figure used for fuel consumption and every route mile. `tank_capacity_gallons` is rounded to 3 places for display.

Rounding and totals follow [ALGORITHM.md](ALGORITHM.md#9-numbers-and-rounding): totals are sums of the rounded purchases, so displayed values can differ from the exact identity by a few thousandths of a gallon.

### Field meanings
| Field | Meaning |
|---|---|
| `origin_purchase` | Required object in every success response, never `null` |
| `fuel_stops` | Physical en-route stops only, in route order. A station visited twice may appear twice, each with its own `route_mile`. The origin station may also appear here on a later visit, with the same `opis_id` as in `origin_purchase` |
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
| 422 | `NO_ORIGIN_FUEL_PRICE`, `NO_FEASIBLE_FUEL_PLAN` | Fuel network cannot support the trip |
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

`429` and `503` responses include `Retry-After`. If the gap runs to the destination, `next_station_mile` equals the route distance.

### Infeasible journey
```json
{ "error": { "code": "NO_FEASIBLE_FUEL_PLAN", "message": "No station within range on part of the route.", "details": { "gap_start_mile": 612.4, "next_station_mile": 1180.0, "max_range_miles": 500 }, "request_id": "b1d3" } }
```

### Routing failure
```json
{ "error": { "code": "ROUTING_UNAVAILABLE", "message": "The routing service is temporarily unavailable.", "details": {}, "request_id": "b1d4" } }
```

## Performance
A cached plan makes no external call; a miss normally makes one (at most three attempts on transient failures, each taking its own rate-limit token). Without Redis, the shared limiter and cache are unavailable, so planning returns 503 rather than calling the provider. Responses include a `Server-Timing` header. Compression is enabled for large geometry.
