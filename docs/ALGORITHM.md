# Fuel Optimization Algorithm

> **Two models.** Part A (sections 1 to 9 below) is the fixed-route algorithm: stations sit
> at positions along the route and detours are ignored. It runs when `DETOUR_ENABLED=false`
> and its proof is unchanged. **Part B (end of this file) is the detour-aware algorithm that
> runs by default.** It replaces Part A's greedy procedure, because Part A's proof assumes
> fixed positions, which detours break (B.1). Part B has its own proof and validation.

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


---

# Part B. Detour-aware optimization

Used when `DETOUR_ENABLED=true` (the default). Code: `routing/services/detour.py`
(access distances) and `routing/services/detour_optimizer.py` (the optimizer).

## B.1 Why Part A's proof does not carry over

Part A rests on one fact: every candidate has a fixed odometer position, so the distance
between any two purchase points does not depend on which stops are chosen. With road
detours, a station's odometer position depends on the detours of every earlier stop, so
positions are path-dependent and the fixed-route lower bound and greedy argument no longer
apply. Part B models legs instead of positions.

## B.2 Model

Units: all distances and fuel are integer **hundredths of a mile of range**. `R` is the
maximum range in those units, `p` a price per gallon scaled by 10^8 to an integer. Fuel is
measured as range, so 10 MPG vs another MPG only scales the final dollar cost.

**Route-access nodes.** A node is one visit to one station with four integers:

- `e`: route mile where the vehicle leaves the main route,
- `r >= e`: route mile where it rejoins,
- `a`: road distance route(e) -> station,
- `b`: road distance station -> route(r) (separate from `a`, so one-way and asymmetric
  roads are respected).

Its **extra distance** is `a + b - (r - e)`; it is never negative (B.7 explains the clamp).
The origin is node 0 with `e = r = a = b = 0` and the price of the best nearby station; the
destination is a final stop at mile `D` with `a = 0`.

**Legs.** Driving from stop `i` to stop `j` means: rejoin the route at `r_i`, follow it to
`e_j`, leave, reach the station:

    L(i, j) = b_i + (e_j - r_i) + a_j          valid only if r_i <= e_j and L(i, j) <= R

Journey distance is the sum of the legs of the chosen sequence. This equals
`D + sum(extra)` over the chosen stops.

**Order.** Sort nodes by `(e, r, station, a, b)`. An edge `i -> j` exists when `r_i <= e_j`.
Because nodes are sorted by `e`, a backwards edge (`j` before `i` in sort order) can only
join two nodes with `e = r` at one identical route point (`e_i = r_i = e_j = r_j`): then
either order is allowed and they are processed as a *same-point group*. A node is used at
most once per plan. The same physical station may appear as several nodes (visits at
different route miles).

**Fuel.** A plan is a sequence `v_0 = origin, v_1 ... v_m, v_{m+1} = destination`. Let
`d_k` be the fuel on leaving `v_k` (after buying), `f_k = d_{k-1} - L_{k-1}` the fuel on
arriving (`f_0 = 0`), and `z_k = d_k - f_k` the amount bought. Constraints:

    z_k >= 0,    d_k <= R,    d_k >= L_k     (the next leg is reachable)

`TRIP_FUEL`: `d_0` is free (the tank starts empty). `FULL_TANK`: `d_0 = R`.
**Cost** = `sum p_k z_k` (stops 0..m; the destination buys nothing). Substituting `z_k`:

    cost = sum_{k=0..m} (p_k - p_{k+1}) d_k + sum_{k=1..m} p_k L_{k-1},     p_{m+1} := 0

## B.3 The optimization problem

Given the nodes, choose a valid sequence and fuel levels `d_k` minimizing cost, or report
infeasibility. "Valid" includes the range constraint on every leg, which is where detours
enter feasibility: a station that is reachable on the route can be unreachable once its
`a` and `b` are added.

## B.4 Lemmas

Fix an instance. Call a plan *reduced* if every stop `k = 1..m` has `z_k > 0` (every stop
buys something).

**Lemma 1 (non-buying stops can be dropped).** If `z_k = 0` for some `1 <= k <= m`, deleting
`v_k` gives a valid plan of no greater cost.
*Proof.* `L(i,k) + L(k,j) - L(i,j) = a_k + b_k - (r_k - e_k) >= 0`, so the new leg is no
longer than the two it replaces; it is valid because `r_i <= e_k <= r_k <= e_j`. Since
`z_k = 0`, `d_i >= L(i,k) + L(k,j) >= L(i,j)`, so the new leg is within range, and arrival
fuel at `v_j` rises by the distance saved. Keep `v_j`'s departure fuel as it was by buying
correspondingly less there (if the extra arrival fuel exceeds what `v_j` bought, it departs
with more fuel, which can only relax later constraints). Capacity holds because arrival fuel
never exceeds `d_i <= R`, and no purchase grows, so cost does not increase. ∎

**Lemma 2 (buy just enough before a strictly cheaper stop).** In every optimal plan, if
`p_{k+1} < p_k` then `d_k = max(L_k, f_k)`.
*Proof.* Otherwise `d_k > L_k` (so `f_{k+1} > 0`) and `d_k > f_k` (so `z_k > 0`). Move one
unit from `z_k` to `z_{k+1}`: `d_k` and the fuel on arrival at `v_{k+1}` each fall by one,
`d_{k+1}` is unchanged, all constraints still hold, and cost falls by `p_k - p_{k+1} > 0`.
Contradiction. For the destination (`p_{m+1} = 0 < p_m`) this says the last stop buys exactly
what it needs. ∎

**Lemma 3 (fill before an equal-or-dearer stop).** Among optimal plans with the fewest stops,
take one that is lexicographically greatest in `(d_0, d_1, ..., d_m)`. In it, if
`p_{k+1} >= p_k` and `v_k` is not a forced-full origin, then `d_k = R`.
*Proof.* Suppose `d_k < R`. The plan is reduced (otherwise Lemma 1 gives an optimal plan
with fewer stops), so `z_{k+1} > 0` (for `k = m`, Lemma 2 applies instead because
`p_{m+1} = 0`). Move one unit from `z_{k+1}` to `z_k`: capacity at `v_k` allows it
(`d_k < R`), `d_{k+1}` is unchanged, cost changes by `p_k - p_{k+1} <= 0`. The new plan is
optimal, has the same number of stops and a lexicographically greater `d`. Contradiction.
Lemma 2 still holds in the new plan, since it holds for every optimal plan. ∎

**Corollary (restricted transitions suffice).** Some optimal plan is reduced and, for every
consecutive pair, leaves `v_k` with

    d_k = max(f_k, L_k)   if p_{k+1} < p_k          (rule R1)
    d_k = R               otherwise                  (rule R2; the origin is forced to R
                                                      under FULL_TANK)

The same argument applies to every suffix problem (start at node `j` with arrival fuel `f`),
which is what the dynamic program needs.

## B.5 Dominance

State = (node `j`, arrival fuel `f`, cost so far `c`, set `U` of stations already used at
`j`'s route point, for same-point groups). **State `B = (c2, f2, U2)` dominates `A = (c1, f1, U1)` at node `j`
when `U2 ⊆ U1` and `c2 + p_j * max(0, f1 - f2) <= c1`.**

*Proof.* Take any continuation of `A` that departs `j` with fuel `d_A >= f1`. `B` departs
with `d_B = max(d_A, f2)`; if `f2 < d_A` it buys `d_A - f2` here at price `p_j`. Its cost
at `j` is at most `A`'s: if `f2 >= d_A` then `f2 >= f1` and `c2 <= c1`; otherwise
`c2 + p_j(d_A - f2) <= c2 + p_j max(0, f1 - f2) + p_j(d_A - f1) <= c1 + p_j(d_A - f1)`.
`B` then follows `A`'s route (allowed because `U2 ⊆ U1`) with at least as much fuel at
every node, and can always reduce its later purchases to match `A`'s departures, so it never
costs more. ∎

The condition `U2 ⊆ U1` matters. An earlier version of this code pruned on `(c, f)` alone
and the oracle found optimal plans it discarded (B.10).

## B.6 Algorithm

1. Sort nodes; index 0 is the origin, `1..n` the stations, `n+1` the destination.
2. Process indexes in order. For a single node: prune its states by B.5, then relax every
   edge `i -> j` with `r_i <= e_j`, `e_j - r_i <= R`, `L(i,j) <= R`: compute `d_k` by R1/R2
   (`departure_fuel`), skip if `d < L`, and add a state at `j` with cost
   `c + p_i (d - f)`, arrival fuel `d - L`, odometer `+ L`.
3. A same-point group is processed to a fixpoint (repeat prune-and-relax until no member
   receives a new state); a node is never reused within the group (the set `U`).
4. The answer is the cheapest state at the destination, ties broken by shorter total
   distance, then by node order (deterministic). Reconstruct by following predecessors.
5. If the destination is unreachable, report the farthest route mile reachable and the
   next station beyond it (`Infeasible`), as in Part A.

All arithmetic is integer: distances and fuel in hundredths of a mile, costs as
`price * 10^8 * range`. Dollars are computed once at the end by the same exact `Decimal`
routine as Part A (`summarize`), so there are no phantom purchases or rounding-induced
infeasibility.

## B.7 Where distances come from (and what is approximate)

`detour.py` samples route *anchors* at `DETOUR_ANCHOR_OFFSETS_MILES` around each station's
projection (default -2, 0, +2 miles), asks the routing provider's Table service for the
full road-distance matrix between anchors and stations in one request per batch, and for each
station picks the anchor pair `(x, y)`, `x <= y`, minimizing `a(x) + b(y) - (y - x)`. The
nearest route point is **not** assumed best: the oracle-style unit test forces a case where
the best exit is two miles earlier. Road distances are rounded **up** to hundredths of a mile.
If the provider's numbers make a detour shorter than the route it replaces (snapping noise),
`b` is raised so the extra distance is zero; a detour is never reported as a saving.

## B.8 What the guarantee covers, and what it does not

**Guaranteed (proved in B.4/B.5, validated in B.10):** for the nodes the optimizer is given,
the plan is a minimum-cost plan under the leg model above, with exact arithmetic, or the
journey is correctly reported infeasible.

**Not guaranteed. The result is *not* the global optimum over all possible drives:**

- **Shortlist (heuristic).** At most `DETOUR_MAX_CANDIDATES` visits are evaluated, chosen by
  price within route stretches *before* road distances are known. A better station that was
  not shortlisted is invisible to the optimizer. The response reports how many were
  considered, shortlisted and evaluated (`metadata.detour`).
- **One exit/re-entry pair per station**, from a few anchors, not every possible ramp.
- **The vehicle rejoins the main route between stops.** Driving directly from one station to
  the next by local roads is not modelled.
- **Origin.** The first purchase is priced from a station near the start and its access
  distance is not modelled (unchanged from Part A, section 4.3).
- Station positions are whatever is stored, with their precision; only override and
  high-confidence OSM positions are used by default.
- Prices are static; no traffic, tolls, time limits or fuel-card discounts.
- The routing provider's distances are taken as exact; the final via-point route is a check
  (`journey.model_delta_miles`), not an input.

## B.9 Complexity

Let `n` be the nodes and `s` the states kept per node. Relaxation is `O(n * s)` edges per node,
so `O(n^2 s)` overall. `s` is bounded by dominance but has no proved polynomial bound;
same-point groups multiply it by at most `2^g` for a group of size `g`. The shortlist caps
`n` (default 20). **Measured** (this sandbox, random instances on a 2,500-mile route with 500
miles of range, wall clock): 20 nodes 0.2 ms, 40 nodes 1.1 ms, 60 nodes 2.8 ms, 100 nodes
16 ms. Stations sharing one exit (the exponential case): 8 stations 1.3 ms, 10 stations
2.4 ms, 12 stations 4.8 ms. Planning with 20 evaluated stations spent under 1 ms in the
optimizer (`scripts/measure_offline.py`).

## B.10 Validation

- **Independent oracle** (`tests/test_detour_optimizer.py`): enumerates every ordered subset
  of nodes and, for each, every integer purchase schedule by dynamic programming over fuel.
  It shares no code with the optimizer and uses no lemma. The test suite compares costs and
  feasibility on 1,000 seeded cases (400 general, 600 with stations clustered on identical
  points) and replays each returned plan independently (fuel within `[0, R]`, cost adds up,
  stops ordered, route continuity).
- **Larger sweeps, run ad hoc and reproducible with `scripts/oracle_sweep.py`:** 40,000 general
  and 40,000 clustered cases after the final fix, 0 mismatches. Roughly half of the cases are
  infeasible and are checked too.
- **What the sweeps found.** A 6,000-case sweep disagreed twice: the first model ordered nodes
  strictly by index and could not visit two stations at one exit in the cheaper order (fixed
  by same-point groups). A clustered sweep then found six more: dominance pruning that ignored
  which stations were already used at a point (fixed by the set `U`). The 1,000-case suite
  alone did not expose either. Both are now permanent regression tests.
- **Mutation tests:** always-exact, always-fill, inverted-price rules and fuel-blind dominance
  are each caught by the oracle comparison; disabling pruning entirely changes no result
  (pruning is an optimization only).
- **Regression against Part A:** with `a = b = 0` and `e = r` the detour optimizer returns the
  same cost as the proven fixed-route optimizer on 150 seeded cases.
- Not covered by the oracle: the route-access evaluation (`detour.py`) is tested separately
  with a fake road network; real provider distances are unverified here (see docs/TESTING.md).
