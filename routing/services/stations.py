"""In-memory spatial index of fuel stations, built once per process from the database.

~6.7k stations fit comfortably in a few numpy arrays, so every request does its spatial
work in memory (milliseconds) rather than issuing per-station queries.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from .geo import chord_to_miles, densify, miles_to_chord, to_unit_xyz


@dataclass
class StationIndex:
    ids: np.ndarray  # FuelStation primary keys
    lat: np.ndarray
    lon: np.ndarray
    price: np.ndarray
    xyz: np.ndarray
    records: list[dict]  # serialisable station info, aligned with arrays

    def __len__(self):
        return len(self.ids)


_lock = threading.Lock()
_index: StationIndex | None = None


def get_station_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = _build_index()
    return _index


def invalidate_station_index() -> None:
    global _index
    with _lock:
        _index = None


def _build_index() -> StationIndex:
    from routing.models import FuelStation

    rows = list(
        FuelStation.objects.values(
            "id", "opis_id", "name", "address", "city", "state", "retail_price", "latitude", "longitude"
        )
    )
    lat = np.array([r["latitude"] for r in rows], dtype=float)
    lon = np.array([r["longitude"] for r in rows], dtype=float)
    records = [
        {
            "opis_id": r["opis_id"],
            "name": r["name"],
            "address": r["address"],
            "city": r["city"],
            "state": r["state"],
            "price_per_gallon": float(r["retail_price"]),
            "lat": r["latitude"],
            "lon": r["longitude"],
        }
        for r in rows
    ]
    return StationIndex(
        ids=np.array([r["id"] for r in rows], dtype=np.int64),
        lat=lat,
        lon=lon,
        price=np.array([float(r["retail_price"]) for r in rows], dtype=float),
        xyz=to_unit_xyz(lat, lon) if rows else np.empty((0, 3)),
        records=records,
    )


@dataclass
class RouteCandidate:
    station: int  # index into StationIndex arrays
    route_mile: float  # distance along the route of the closest route point
    detour_miles: float  # straight-line distance from the route to the station's town


def stations_along_route(
    index: StationIndex,
    lat: np.ndarray,
    lon: np.ndarray,
    cum_miles: np.ndarray,
    max_detour_miles: float,
) -> list[RouteCandidate]:
    if len(index) == 0 or len(lat) < 2:
        return []
    # Cheap prefilter: stations inside the route's bounding box (+ margin).
    margin_deg = max_detour_miles / 50.0 + 0.05  # ~>= max_detour in degrees at US latitudes
    in_box = (
        (index.lat >= lat.min() - margin_deg)
        & (index.lat <= lat.max() + margin_deg)
        & (index.lon >= lon.min() - margin_deg * 1.6)
        & (index.lon <= lon.max() + margin_deg * 1.6)
    )
    cand = np.nonzero(in_box)[0]
    if cand.size == 0:
        return []

    step = max(0.25, min(1.0, max_detour_miles / 4))
    d_lat, d_lon, d_cum = densify(lat, lon, cum_miles, step_miles=step)
    tree = cKDTree(to_unit_xyz(d_lat, d_lon))
    chord, nearest = tree.query(index.xyz[cand], k=1, distance_upper_bound=miles_to_chord(max_detour_miles))
    hit = np.isfinite(chord)
    detour = chord_to_miles(chord[hit])
    route_mile = d_cum[nearest[hit]]
    return [
        RouteCandidate(int(s), float(m), float(d))
        for s, m, d in zip(cand[hit], route_mile, detour)
    ]
