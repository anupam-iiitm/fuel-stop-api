"""Cheapest refuelling plan along a fixed route (the classic "gas station problem").

Model
-----
* Stations are points on the route at a known mile marker with a price per gallon.
* The tank holds ``range_miles`` worth of fuel; partial fills are allowed.
* Greedy rule, provably optimal for a single fixed path with partial fills:
    at the current station, look ahead within one full tank;
      - if a station that is no more expensive is reachable, buy *just enough* to reach the
        first such station;
      - otherwise fill the tank here and drive to the cheapest station within range.
  The destination is modelled as a free station so we never buy fuel we don't burn.

Complexity is O(n * w) where w is the number of stations within one tank (a few hundred at
most), i.e. well under a millisecond for a coast-to-coast route.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import inf

EPS = 1e-9


class InfeasibleRoute(Exception):
    """A gap between consecutive stations (or start/finish) exceeds the vehicle's range."""

    def __init__(self, message: str, at_mile: float, gap_miles: float):
        super().__init__(message)
        self.at_mile = at_mile
        self.gap_miles = gap_miles


@dataclass(frozen=True)
class StationOnRoute:
    key: int  # caller's identifier (index into station arrays)
    mile: float
    price: float


@dataclass
class Purchase:
    key: int
    mile: float
    price: float
    gallons: float
    cost: float
    fuel_on_arrival_gallons: float


@dataclass
class FuelPlan:
    purchases: list[Purchase]
    total_cost: float
    total_gallons_purchased: float
    total_gallons_used: float
    start_fuel_gallons: float
    end_fuel_gallons: float


def plan_fuel_stops(
    total_miles: float,
    stations: list[StationOnRoute],
    range_miles: float = 500.0,
    mpg: float = 10.0,
    start_fuel_miles: float | None = None,
) -> FuelPlan:
    if start_fuel_miles is None:
        start_fuel_miles = range_miles
    start_fuel_miles = max(0.0, min(start_fuel_miles, range_miles))

    on_route = sorted(
        (s for s in stations if -EPS <= s.mile <= total_miles + EPS),
        key=lambda s: (s.mile, s.price),
    )
    # Node 0 = origin (cannot buy), last node = destination (free, so we arrive empty).
    miles = [0.0] + [min(max(s.mile, 0.0), total_miles) for s in on_route] + [total_miles]
    prices = [inf] + [s.price for s in on_route] + [-1.0]
    keys = [-1] + [s.key for s in on_route] + [-1]
    last = len(miles) - 1

    fuel = start_fuel_miles  # measured in miles of driving
    i = 0
    purchases: list[Purchase] = []
    bought_total = 0.0

    def buy(node: int, amount_miles: float, fuel_before: float):
        nonlocal bought_total
        if amount_miles <= EPS:
            return
        if prices[node] == inf:
            gap = miles[node + 1] - miles[node] if node + 1 <= last else 0.0
            raise InfeasibleRoute(
                f"Starting fuel ({start_fuel_miles:.0f} mi) cannot reach the first fuel station "
                f"near the route ({miles[node + 1]:.0f} mi away).",
                at_mile=miles[node],
                gap_miles=gap,
            )
        gallons = amount_miles / mpg
        bought_total += gallons
        if purchases and purchases[-1].key == keys[node] and abs(purchases[-1].mile - miles[node]) < EPS:
            purchases[-1].gallons += gallons
            purchases[-1].cost += gallons * prices[node]
        else:
            purchases.append(
                Purchase(keys[node], miles[node], prices[node], gallons, gallons * prices[node], fuel_before / mpg)
            )

    while i < last:
        here = miles[i]
        reach = here + range_miles
        # Stations reachable on a full tank from here, in route order.
        j = i + 1
        cheaper = None
        best = None
        while j <= last and miles[j] <= reach + EPS:
            if cheaper is None and prices[j] <= prices[i]:
                cheaper = j
                break
            if best is None or prices[j] < prices[best] or (prices[j] == prices[best]):
                # On price ties prefer the farther station (fewer stops).
                best = j
            j += 1

        if cheaper is None and best is None:
            gap = miles[i + 1] - here
            raise InfeasibleRoute(
                f"No fuel station within {range_miles:.0f} miles after route mile {here:.0f} "
                f"(next one is {gap:.0f} miles away).",
                at_mile=here,
                gap_miles=gap,
            )

        if cheaper is not None:
            target = cheaper
            buy(i, (miles[target] - here) - fuel, fuel)
            fuel = max(fuel, miles[target] - here)
        else:
            # Nothing cheaper within a full tank (never true at the origin, whose price is
            # infinite): fill up here and move to the cheapest station in range.
            target = best
            buy(i, range_miles - fuel, fuel)
            fuel = range_miles

        fuel -= miles[target] - here
        i = target

    total_cost = sum(p.cost for p in purchases)
    return FuelPlan(
        purchases=purchases,
        total_cost=total_cost,
        total_gallons_purchased=bought_total,
        total_gallons_used=total_miles / mpg,
        start_fuel_gallons=start_fuel_miles / mpg,
        end_fuel_gallons=max(fuel, 0.0) / mpg,
    )


def plan_fuel_stops_practical(
    total_miles: float,
    stations: list[StationOnRoute],
    range_miles: float = 500.0,
    mpg: float = 10.0,
    start_fuel_miles: float | None = None,
    stop_penalty: float = 0.0,
    resolution_miles: float = 0.5,
) -> FuelPlan:
    """Minimise ``fuel cost + stop_penalty * number_of_stops``.

    The pure-cost greedy happily stops to buy one gallon to save four cents. A small
    per-stop penalty (think: the value of 10 minutes off the highway) removes those stops
    while giving up only cents. Solved exactly (up to ``resolution_miles``) with a DP over
    (station, fuel level) that runs as ~10 numpy vector ops per station; the chosen stop set
    is then re-priced exactly with the greedy, which is optimal for a fixed set of stops.
    """
    if start_fuel_miles is None:
        start_fuel_miles = range_miles
    start_fuel_miles = max(0.0, min(start_fuel_miles, range_miles))
    if stop_penalty <= 0:
        return plan_fuel_stops(total_miles, stations, range_miles, mpg, start_fuel_miles)

    import numpy as np

    on_route = sorted((s for s in stations if -EPS <= s.mile <= total_miles + EPS), key=lambda s: (s.mile, s.price))
    unit = resolution_miles
    levels = int(np.floor(range_miles / unit))
    idx = np.arange(levels + 1)
    A = np.full(levels + 1, inf)
    A[int(np.floor(start_fuel_miles / unit))] = 0.0
    pos_prev = 0
    stopped_hist, from_hist, pos_hist = [], [], []

    def advance(A, d):
        if d <= 0:
            return A
        out = np.full_like(A, inf)
        if d <= levels:
            out[: levels + 1 - d] = A[d:]
        return out

    for s in on_route:
        pos = int(np.ceil(s.mile / unit - 1e-9))  # round distances up: stay conservative
        A = advance(A, pos - pos_prev)
        pos_prev = pos
        c = s.price * unit / mpg  # dollars per fuel unit
        val = A - idx * c
        run_min = np.minimum.accumulate(val)
        is_min = val <= run_min
        arg = np.maximum.accumulate(np.where(is_min, idx, 0))
        bought = run_min + idx * c + stop_penalty
        take = bought < A - 1e-12
        stopped_hist.append(take)
        from_hist.append(arg)
        pos_hist.append(pos)
        A = np.where(take, bought, A)

    end_pos = int(np.ceil(total_miles / unit - 1e-9))
    A = advance(A, end_pos - pos_prev)
    if not np.isfinite(A).any():
        # Same error reporting as the exact greedy.
        return plan_fuel_stops(total_miles, stations, range_miles, mpg, start_fuel_miles)

    level = int(np.argmin(A))
    chosen = []
    nxt_pos = end_pos
    for k in range(len(on_route) - 1, -1, -1):
        level += nxt_pos - pos_hist[k]  # fuel after leaving station k
        if stopped_hist[k][level]:
            chosen.append(on_route[k])
            level = int(from_hist[k][level])
        nxt_pos = pos_hist[k]
    chosen.reverse()
    try:
        return plan_fuel_stops(total_miles, chosen, range_miles, mpg, start_fuel_miles)
    except InfeasibleRoute:  # rounding edge case: fall back to the exact pure-cost plan
        return plan_fuel_stops(total_miles, stations, range_miles, mpg, start_fuel_miles)
