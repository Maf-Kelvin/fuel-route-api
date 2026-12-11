# Fuel Optimization Algorithm

> **Status:** implemented in `routing/services/optimizer.py`, `visits.py`, `station_match.py` and `pricing.py`. The proof is hand-written and has not been machine-checked.

## 1. Problem
Given a fixed route of length `D` miles and priced candidates at known route miles, choose where to buy fuel and how much, so the trip is feasible and spend is minimal. "Minimal" always means *for this route and this candidate set*. The route is not re-optimized for fuel.

## 2. Definitions
| Term | Definition |
|---|---|
| `R` | Maximum range, default 500 mi |
| `MPG` | Default 10 |
| `C` | Tank capacity `R / MPG`, default 50 gal |
| Candidate | One **visit** of the route to a station ([section 4](#4-candidate-preparation)): `(station, route_mile, price)` |
| `m_i`, `p_i` | Route mile (driven distance, never straight-line) and price (`Decimal`, USD/gal) |
| Purchased `P` | All gallons bought, **including** the origin purchase |
| Consumed | `D / MPG` |
| `F_start` | Fuel in the tank before any purchase: 0 under both supported policies |
| `F_end` | Remaining fuel at the destination |

**Canonical distance.** `D` is the provider distance in metres divided by 1609.344, rounded `ROUND_HALF_UP` to 0.01 mi. The same `D` drives fuel use, route miles and the response. If `D` is `0.00`, the request is rejected before optimization.

**Exact arithmetic.** The optimizer works in **miles of range**, not gallons. `D`, route miles and `R` are exact multiples of 0.01 mi, so every level and purchase is exact. Gallons (`miles / MPG`) are derived only when reporting. This prevents division residues from creating tiny false purchases or shortfalls.

**Remaining-fuel identity (authoritative accounting rule):**

```text
F_end = F_start + P - D / MPG
```

## 3. Starting fuel
Both policies use a **virtual origin purchase point** at mile 0, priced at the cheapest eligible station within the origin radius (straight-line, default 25 mi) of the start; ties go to the nearer station, then the lower ID. The access detour is excluded from distance and fuel. No station in the radius means `NO_ORIGIN_FUEL_PRICE`.

| | `TRIP_FUEL` (default) | `FULL_TANK` (optional) |
|---|---|---|
| Fuel on departure | 0 | 50 gal (`C`), all bought at the origin |
| Origin purchase | Only what is needed to reach the next appropriate stop or the destination, at most `C` | Always `C` |
| Purchased vs consumed | Equal | Purchased exceeds consumed when `D < R`; equal otherwise |
| `F_end` in an optimal plan (follows from the identity) | 0 | `max(0, C − D/MPG)` |
| 240 mi example | Buy 24, use 24, 0 left | Buy 50, use 24, 26 left |

The origin purchase counts in total gallons and cost, is reported separately, and is never an en-route stop. Every successful plan has one: under `TRIP_FUEL` the vehicle starts empty and `D > 0`, so a positive amount must be bought; under `FULL_TANK` it is `C`.

## 4. Candidate preparation

### 4.1 What counts as a separate visit
Let `d(s)` be the distance from a station to the route point at route mile `s`, and `H = PASS_RECEDE_MILES` (default 2). Scanning `s` from 0 to `D`:
1. Start in a visit. Track its smallest `d` and where it occurs (ties: the earliest mile).
2. The visit ends once `d` has risen at least `H` above that smallest value.
3. Then track the largest `d` since. A new visit starts once `d` has fallen at least `H` below that largest value.
4. At the end of the route, close any open visit.
5. A visit yields one candidate, at its closest point, only if its smallest `d <= CORRIDOR_MILES`.

**The corridor decides eligibility, not splitting.** Leaving the corridor and re-entering it does not by itself create a new visit. Only the move-away-and-return rule does.

- **Guaranteed split:** if the route reaches `d >= CORRIDOR_MILES + H` between two stretches inside the corridor, they are separate visits. (The first stretch has a minimum within the corridor, so the rise is at least `H`; the return into the corridor is a fall of at least `H`.)
- **Not guaranteed:** a shallower exit and re-entry may or may not split, depending on whether both movements reach `H`.

Examples with a 10 mi corridor and `H = 2`:

| `d` along the route (miles) | Visits | Candidates |
|---|---|---|
| 9.9 → 10.1 → 9.9 (0.2 mi across the boundary) | 1 | 1, at the first 9.9 |
| 8 → 10.1 → 9.9 | 1: it ended, but the 0.2 fall starts no new one | 1, at 8 |
| 9.5 → 11 → 9 | 1: rise of 1.5 is below `H` | 1, at 9 |
| 9 → 12 → 9 | 2 | 2 |
| 9.9 → 11.9 → 9.9 (exactly `H`) | 2 | 2 |
| 1 → 6.1 → 1, never leaving the corridor | 2 | 2 |

`H` measures station-to-road distance, never route miles, so two visits 12 route miles apart are both kept.

**Limitations:** movements under `H` are treated as noise. A route that circles a station, or hovers near the corridor edge for many miles without moving `H` away and back, gives one candidate, so a later stretch near that station is not offered.

#### Sampling the route
Samples are taken from route geometry, not at fixed intervals, so no extremum or crossing can fall between them:
- Project the route and station into one local equirectangular plane **centred on that station**, so `d` is continuous at shared vertices.
- Each route segment is a straight line in this plane, and distance to a point is convex along it. Take its **start, closest point (if interior) and end**. `d` is monotone between consecutive samples.
- A sample's route mile is interpolated linearly along the segment from cumulative mileage (haversine, scaled so the total equals `D`).
- For speed, vertices less than 0.25 mi from the previous kept vertex are skipped; route miles still come from the full geometry.
- Round `d` to 0.01 mi before any threshold comparison.
- Treat `d` as `min(d, CORRIDOR_MILES + H)`. Stretches the spatial index does not return take that value. This does not change which candidates result.

The crossings are exact for this planar model of the OSRM polyline, not for the road on the ground.

### 4.2 Preparation steps
1. **Visits** as above. A station may have several candidates.
2. **Departure visit.** The origin station's first visit is removed if its closest point is within the first `ORIGIN_RADIUS_MILES` route miles, because `origin_purchase` already represents it. All its other visits are ordinary candidates, so the same station can appear in both `origin_purchase` and `fuel_stops`.
3. **Quantize** route miles and `D` to 0.01 mi.
4. **Drop** candidates with `m >= D` (the destination is never a purchase point) or an invalid price.
5. **Collapse equal positions.** At the same quantized mile keep the cheapest (then smaller offset, then lower ID).
6. **Drop** candidates at mile 0.00. Startup validation requires `ORIGIN_RADIUS_MILES >= CORRIDOR_MILES`, so none can be cheaper than the origin.

Positions are now strictly increasing and inside `(0, D)`.

### 4.3 The origin approximation
- The origin purchase is priced using an eligible station within `ORIGIN_RADIUS_MILES` of the start.
- The access detour to it is not included in route distance or fuel consumption.
- That station's departure visit is not offered as a separate physical purchase.
- A genuinely later visit remains eligible, so one station ID may appear in both `origin_purchase` and `fuel_stops`.

**Limitation:** if the origin station lies a few miles along the route, the model cannot top up there on departure. This can increase cost, or make a plan near the range limit infeasible.

## 5. Procedure
All quantities are miles of range; `R`, `pos`, `fuel` and `buy` are exact.
```text
pos = 0; price = origin price; fuel = 0
if FULL_TANK: record purchase R at origin; fuel = R; price = +infinity

loop:
    window  = candidates with pos < m <= pos + R and m < D, ordered by m
    cheaper = first c in window with c.price < price
    if cheaper exists:
        target = cheaper
        buy    = max(0, target.m - pos - fuel)
    else if D - pos <= R:
        target = destination
        buy    = max(0, D - pos - fuel)
    else if window is empty:
        return INFEASIBLE(gap starting at pos)
    else:
        target = cheapest c in window          # tie: the farthest
        buy    = R - fuel
    record purchase buy at pos if buy > 0
    fuel = fuel + buy - (target.m - pos)
    if target is destination: return plan
    pos, price = target.m, target.price
```
A purchase of `buy` miles is `buy / MPG` gallons and costs `price × buy / MPG`.

**Forward progress:** every target has a mile strictly greater than `pos`, so the loop runs at most `n + 1` times.

## 6. Correctness

### 6.1 Model
Measure fuel in **miles of driving** (gallons × `MPG`), so the tank holds `R`. Purchase sources are
`x_0 = 0 < x_1 < ... < x_n < D`, with prices `p_k > 0`.
**Source 0 is the virtual origin, under both policies**; sources `1..n` are the prepared candidates.

The variables are the purchases `z_k >= 0`. Let `Z_k = z_0 + ... + z_k`. Cost is `Σ p_k z_k / MPG`.

| Policy | Origin purchase `z_0` |
|---|---|
| `TRIP_FUEL` | Decision variable, `0 <= z_0 <= R` |
| `FULL_TANK` | Fixed `z_0 = R`; its cost `p_0 R / MPG` is a constant in every plan |

A plan is feasible when the tank is never negative and never above `R`: `Z_k − x_k <= R` for each `k`, `Z_k >= x_(k+1)` for each `k < n`, and `Z_n >= D`.

### 6.2 Lower bound
Give purchase `k` the stretch of potential fuel coverage `I_k = (Z_(k−1), Z_k]` (with `Z_(−1) = 0`), using fuel in the order bought. Only the part of that stretch consumed during the trip is counted:

`I_k_trip = I_k ∩ (0, D]`.

The consumed portions partition `(0, D]` without overlap. Any part of a purchase interval beyond `D` is unused fuel remaining at the destination, not fuel consumed on the route.

For `t` in `I_k_trip`:
- `t > Z_(k−1) >= x_k`, because the vehicle had not run out on reaching `x_k`;
- `t <= Z_k <= x_k + R`, by tank capacity.

So each consumed mile is fuelled from a source in `W(t) = { k : t − R <= x_k < t }`. Origin fuel is covered by this: `I_0 = (0, z_0]`, usable until burned. The consumed stretches cover `(0, D]` without overlap. With `f(t) = min{ p_k : k in W(t) }`:

- `TRIP_FUEL`: `cost >= (1/MPG) ∫ f(t) dt` over `(0, D]`. The origin's variable purchase is included, as source 0.
- `FULL_TANK`: the origin purchase is fixed at `R` miles of range, so `I_0 = (0, R]` and its full cost is paid. Only `(0, min(R, D)]` of it is consumed on the trip. Hence `cost >= (1/MPG) [ p_0 R + ∫ f(t) dt ]`, the integral over `(R, D]` (empty if `D <= R`). For `t > R`, `W(t)` excludes the origin. If `D < R`, the vehicle still buys a full tank and arrives with `R − D` miles of range unused.

Fuel left after `D` has non-negative cost, so ignoring it keeps the bound valid. If some `W(t)` is empty, no feasible plan exists.

### 6.3 The bound is attainable, within tank capacity
Suppose every `W(t)` is non-empty. For each `t` that needs buying (`(0, D]` for `TRIP_FUEL`, `(R, D]` for `FULL_TANK`) choose a source `σ(t)` in `W(t)` with price `f(t)` (ties: the farthest, so `σ` is constant on finitely many intervals), and buy at each source the total length assigned to it. Under `FULL_TANK`, `σ(t) = 0` on `(0, min(R, D)]`, and the origin purchase stays exactly `R` whatever length is assigned to it; the surplus `max(0, R − D)` stays in the tank.

**Prefix feasibility.** Every `t <= x_k` has `σ(t) < t <= x_k`, so its source is before `x_k`. The fuel bought *before* reaching `x_k` therefore covers `(0, x_k]` (`Z_(k−1) >= x_k`). Nothing bought at `x_k` or later is needed to get there.

At **any** position `y` in `[0, D]`, every `t <= y` has `σ(t) < t <= y`, so it has been bought and burned. If `FULL_TANK` and `D < R`, there are no other purchases and the tank holds `(D − y) + (R − D) = R − y` miles, which lies between `R − D > 0` and `R`. Otherwise there is no surplus, and the tank holds exactly the miles `t` in `(y, D]` whose source is at or before `y`. That amount is
- at least 0, so the vehicle never runs out; and
- at most `R`, because each such `t` satisfies `y < t <= x_σ(t) + R <= y + R`, and these miles do not overlap.

The plan is therefore feasible everywhere and meets the lower bound, so the bound **is** the optimal cost.

### 6.4 The greedy procedure attains it
Let `A_i` be the road mile up to which fuel on board reaches when the greedy arrives at visited source `i`, and `E_i` the mile it reaches after any purchase there. The greedy buys exactly `(A_i, E_i]`, all of it at `x_i`, after arriving there.

**Physical feasibility, by induction.** Suppose `x_i <= A_i <= x_i + R` (true at the origin, where `A = 0` for `TRIP_FUEL`; the forced purchase then gives `E = R` for `FULL_TANK`). Each branch sets `E_i` to the larger of `A_i` and the target, or to `x_i + R` when filling. So `E_i <= x_i + R` (capacity) and `E_i >= x_j` for the next target `j` (it is reached using only fuel already bought). Hence `x_j <= A_j = E_i <= x_i + R <= x_j + R`.

**Invariant at each visited `i`:** every source `k` before `x_i` with `p_k < p_i` has `x_k + R <= A_i`.

- *Base, `TRIP_FUEL`:* at the origin there is no earlier source.
- *Base, `FULL_TANK`:* the forced purchase gives `E_0 = R`, and the greedy moves to the first source `j` (or the destination) buying nothing more. `A_j = R = x_0 + R`, so the invariant holds at `j`.
- *Step after a fill at `h` to the cheapest `j` in its window:* `A_j = x_h + R`. Any source at or before `h` has reach `x_k + R <= A_j`. A source between `h` and `j` cannot be cheaper than `j`.
- *Step from `h` to the first strictly cheaper `j`:* `A_j = max(A_h, x_j)`. Take `k` before `j` with `p_k < p_j`. It cannot be `h` or lie between `h` and `j` (those cost at least `p_h > p_j`). So it is before `h`, with `p_k < p_h`, and the invariant at `h` gives `x_k + R <= A_h <= A_j`.

**Every mile bought at `i` has `f(t) = p_i`.** Take `t` in `(A_i, E_i]`. Then `x_i < t <= x_i + R`, so `i` is in `W(t)`. A cheaper source in `W(t)` cannot be:
- *before `i`:* its reach is at most `A_i < t`, by the invariant;
- *after `i`:* in the cheaper branch, `t <= x_j` and nothing before `j` is cheaper; in the fill and destination branches, nothing within `R` ahead is cheaper.

The greedy covers `(0, D]` (`TRIP_FUEL`) or `(R, D]` after the forced purchase (`FULL_TANK`), buying nothing beyond `D`, with each mile at `f(t)`. Its cost equals the lower bound.

It reports infeasible only when no source or destination lies within `R` ahead, which makes some `W(t)` empty. Each target is strictly ahead, so it terminates. ∎

### 6.5 Consequences
- Optimal `TRIP_FUEL` plans buy exactly `D/MPG` and end with 0.
- Optimal `FULL_TANK` plans buy `C + max(0, D/MPG − C)` and end with `max(0, C − D/MPG)`. They are optimal *given* the forced purchase.
- With integer positions, `R` and `D`, and `MPG = 1`, the plan in 6.3 buys integer amounts. This justifies the integer test oracle.
- Collapsing equal positions to the cheapest leaves `f(t)` unchanged.

### 6.6 What is not proven
- That the implementation matches section 5. Only tests can check this.
- Optimality of the **rounded** output, or exact tank feasibility of gallons rounded to 3 places. The proof uses exact arithmetic.
- Optimality for unquantized route miles.
- That the prepared candidates are right: coordinates, projection, visit splitting, `H`, and the corridor are modelling choices.
- Optimality with respect to excluded options: the departure visit, detour fuel, stop costs or other routes.

## 7. Cases
| Case | Behaviour |
|---|---|
| Equal prices | Not strictly cheaper. On a fill, prefer the farthest |
| Same route mile | Collapsed to the cheapest |
| Station at the destination | Never purchased |
| Cheaper station exactly at `R` | Reachable |
| Cheaper station just beyond `R` | Considered from a later stop |
| Same station on a later visit | A separate candidate and stop, including the origin station |
| Two close visits to one station at one price | Both candidates kept; a second small top-up is possible at no extra cost |
| Small top-ups | Possible, including a small origin purchase before a cheaper nearby station |
| Gap longer than `R` | `NO_FEASIBLE_FUEL_PLAN` |

## 8. Complexity
`O(n log n)` to prepare. The window scan is `O(n^2)` worst case, typically `O(n*k)` for `k` candidates per window. Space `O(n)`.

## 9. Numbers and rounding

### 9.1 Working precision
- `D`, `R` and route miles are exact multiples of 0.01 mi. Levels, purchases and the remaining range are added and subtracted in these units, with no rounding.
- Prices and `MPG` are `Decimal` values taken from their decimal text, never through binary floating point.
- Gallons (`miles / MPG`) and money (`price × miles / MPG`) are derived in `Decimal`. For money, multiply first and divide once. Cost is never computed from rounded gallons.
- **Proposed implementation requirement:** a `Decimal` context of at least 28 significant digits. This is intended as ample margin for normal inputs; it does not guarantee correct rounding for inputs of arbitrary precision. Accepted `MPG` is limited to 2 decimal places by request validation.
- A quotient that does not terminate (for example with `MPG = 7`) is approximated at that precision. It is not fed back into the optimizer and is not rounded to output places before the final step.
- Remaining fuel is computed as `(purchased miles − D) / MPG`, subtracting in miles before the single division.

### 9.2 Output rounding
- All output rounding is `ROUND_HALF_UP`: gallons to 3 places, money to cents.
- Each purchase's gallons and cost are rounded separately. `total_gallons_purchased` and `total_fuel_cost` are **sums of the rounded purchase values**, so they reconcile with the list.
- `fuel_remaining_gallons` is the unrounded remaining fuel, then rounded.
- A very small purchase can display as `"0.000"` gallons. It is still a purchase and is counted.

### 9.3 Rounding error bounds
The remaining-fuel identity is exact in miles of range, and holds for gallons up to the working precision. Displayed values need not reproduce it. Let `n` be the number of purchases. The bounds below ignore the far smaller working-precision error.

**Sums of rounded purchases**, against the unrounded sums for the same plan:
- Gallons: each purchase is off by at most 0.0005, so `total_gallons_purchased` is off by at most `0.0005 × n` gallons.
- Money: each purchase is off by at most $0.005, so `total_fuel_cost` is off by at most `$0.005 × n`.

**Displayed fuel identity.** `fuel_remaining_gallons` is rounded independently, which needs an additional 0.0005-gallon allowance:

```text
| total_gallons_purchased − D/MPG − fuel_remaining_gallons | <= 0.0005 × (n + 1)
```

`D / MPG` is unrounded here. The extra 0.0005 applies only when unrounded remaining fuel is not exactly representable in 3 places. In an optimal `TRIP_FUEL` plan, or `FULL_TANK` with `D >= R`, remaining fuel is 0 and the tighter `0.0005 × n` applies. With `FULL_TANK` and `D < R`, `n = 1`, so the bound is 0.001 gallons.
