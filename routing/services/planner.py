"""Glue: resolve inputs -> one routing call -> stations near route -> optimal stops -> response."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass

import numpy as np
from django.conf import settings
from django.core.cache import cache

from .external import fetch_route, resolve_location
from .geo import cumulative_miles, decode_polyline, simplify
from .optimizer import StationOnRoute, plan_fuel_stops, plan_fuel_stops_practical
from .stations import get_station_index, stations_along_route


@dataclass
class PlanOptions:
    max_detour_miles: float
    start_fuel_fraction: float = 1.0  # 1.0 = leave with a full tank
    stop_penalty: float = 3.0  # $ per stop traded against fuel cost; 0 = cheapest possible


def plan_trip(start_text: str, finish_text: str, options: PlanOptions) -> dict:
    cfg = settings.FUEL_ROUTE
    range_miles = cfg["VEHICLE_RANGE_MILES"]
    mpg = cfg["VEHICLE_MPG"]
    calls: dict[str, int] = {}
    t0 = time.perf_counter()
    timings = {}

    start = resolve_location(start_text, calls)
    finish = resolve_location(finish_text, calls)
    t1 = time.perf_counter()
    timings["geocode_ms"] = (t1 - t0) * 1000

    route, cached = fetch_route(start, finish, calls)
    t2 = time.perf_counter()
    timings["routing_ms"] = (t2 - t1) * 1000

    pts, cum, route_coords = _route_geometry(route, start, finish)

    index = get_station_index()
    candidates = stations_along_route(index, pts[:, 0], pts[:, 1], cum, options.max_detour_miles)
    by_key = {c.station: c for c in candidates}
    on_route = [StationOnRoute(c.station, c.route_mile, float(index.price[c.station])) for c in candidates]
    start_fuel_miles = options.start_fuel_fraction * range_miles
    # Absolute cheapest plan (exact greedy, < 1 ms); also raises InfeasibleRoute for gaps.
    cheapest = plan_fuel_stops(route.distance_miles, on_route, range_miles, mpg, start_fuel_miles)
    plan = plan_fuel_stops_practical(
        route.distance_miles, on_route, range_miles, mpg, start_fuel_miles, stop_penalty=options.stop_penalty
    )
    t3 = time.perf_counter()
    timings["optimize_ms"] = (t3 - t2) * 1000

    stops = []
    for n, p in enumerate(plan.purchases, start=1):
        rec = index.records[p.key]
        stops.append(
            {
                "stop": n,
                **rec,
                "route_mile": round(p.mile, 1),
                "detour_miles": round(by_key[p.key].detour_miles, 1),
                "fuel_on_arrival_gallons": round(p.fuel_on_arrival_gallons, 2),
                "gallons": round(p.gallons, 2),
                "cost": round(p.cost, 2),
            }
        )

    features = [
        {
            "type": "Feature",
            "geometry": {"type": "LineString", "coordinates": route_coords},
            "properties": {"kind": "route", "distance_miles": round(route.distance_miles, 1)},
        },
        _point(start.lon, start.lat, {"kind": "start", "label": start.label}),
        _point(finish.lon, finish.lat, {"kind": "finish", "label": finish.label}),
    ] + [
        _point(s["lon"], s["lat"], {"kind": "fuel_stop", **{k: v for k, v in s.items() if k not in ("lat", "lon")}})
        for s in stops
    ]

    timings["total_ms"] = (time.perf_counter() - t0) * 1000
    return {
        "start": start.as_dict(),
        "finish": finish.as_dict(),
        "vehicle": {
            "range_miles": range_miles,
            "mpg": mpg,
            "tank_gallons": range_miles / mpg,
            "start_fuel_gallons": round(plan.start_fuel_gallons, 2),
        },
        "route": {
            "distance_miles": round(route.distance_miles, 1),
            "duration_hours": round(route.duration_seconds / 3600, 2),
            "polyline": route.polyline,
            "polyline_precision": 5,
        },
        "fuel_stops": stops,
        "summary": {
            "total_fuel_cost": round(plan.total_cost, 2),
            "total_gallons_purchased": round(plan.total_gallons_purchased, 2),
            "total_gallons_used": round(plan.total_gallons_used, 2),
            "number_of_stops": len(stops),
            "average_price_paid": round(plan.total_cost / plan.total_gallons_purchased, 3)
            if plan.total_gallons_purchased
            else None,
            "stations_considered": len(candidates),
            "max_detour_miles": options.max_detour_miles,
            "stop_penalty": options.stop_penalty,
            # The pure minimum-cost plan, for comparison (same as stop_penalty=0).
            "cheapest_possible": {
                "total_fuel_cost": round(cheapest.total_cost, 2),
                "number_of_stops": len(cheapest.purchases),
            },
        },
        "map": {"type": "FeatureCollection", "features": features},
        "meta": {
            "external_api_calls": {"routing": calls.get("routing", 0), "geocoding": calls.get("geocoding", 0)},
            "route_from_cache": cached,
            "timings_ms": {k: round(v, 1) for k, v in timings.items()},
        },
    }


def _route_geometry(route, start, finish):
    """Decoded vertices, cumulative road miles and simplified display coordinates for a
    route; cached per route so repeated requests skip the work."""
    key = "geom:" + hashlib.sha1(route.polyline.encode()).hexdigest()
    hit = cache.get(key)
    if hit is not None:
        return hit
    pts = decode_polyline(route.polyline)
    if len(pts) < 2:
        pts = np.array([[start.lat, start.lon], [finish.lat, finish.lon]])
    cum = cumulative_miles(pts[:, 0], pts[:, 1])
    if cum[-1] > 0:
        cum *= route.distance_miles / cum[-1]  # align with OSRM's road distance
    # Display geometry: ~30 m tolerance keeps the shape while shrinking the payload ~10x.
    display = np.round(simplify(pts, 0.0003)[:, ::-1], 5).tolist()  # GeoJSON is [lon, lat]
    value = (pts, cum, display)
    cache.set(key, value)
    return value


def _point(lon, lat, props):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [lon, lat]}, "properties": props}
