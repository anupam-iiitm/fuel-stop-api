"""Small, dependency-free geometry helpers (numpy-vectorised)."""

from __future__ import annotations

import numpy as np

EARTH_RADIUS_MILES = 3958.7613


def to_unit_xyz(lat_deg: np.ndarray, lon_deg: np.ndarray) -> np.ndarray:
    lat = np.radians(lat_deg)
    lon = np.radians(lon_deg)
    cos_lat = np.cos(lat)
    return np.column_stack((cos_lat * np.cos(lon), cos_lat * np.sin(lon), np.sin(lat)))


def miles_to_chord(miles: float) -> float:
    """Great-circle distance in miles -> straight-line chord length on the unit sphere."""
    return 2.0 * np.sin(miles / (2.0 * EARTH_RADIUS_MILES))


def chord_to_miles(chord: np.ndarray) -> np.ndarray:
    return 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.clip(chord / 2.0, 0.0, 1.0))


def haversine_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(a))


def cumulative_miles(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    seg = haversine_miles(lat[:-1], lon[:-1], lat[1:], lon[1:])
    return np.concatenate(([0.0], np.cumsum(seg)))


def densify(lat: np.ndarray, lon: np.ndarray, cum: np.ndarray, step_miles: float):
    """Insert interpolated vertices so no two consecutive points are > step_miles apart.

    Long straight interstate segments can have vertices tens of miles apart; densifying
    lets a nearest-vertex query find stations that sit beside the middle of a segment.
    """
    seg = np.diff(cum)
    n_extra = np.maximum(np.ceil(seg / step_miles).astype(int), 1)  # pieces per segment
    total = int(n_extra.sum()) + 1
    seg_idx = np.repeat(np.arange(len(seg)), n_extra)
    # fraction along each segment: 0, 1/k, 2/k, ... (k = pieces in that segment)
    starts = np.concatenate(([0], np.cumsum(n_extra)[:-1]))
    frac = (np.arange(total - 1) - np.repeat(starts, n_extra)) / np.repeat(n_extra, n_extra)
    out_lat = np.empty(total)
    out_lon = np.empty(total)
    out_cum = np.empty(total)
    out_lat[:-1] = lat[seg_idx] + (lat[seg_idx + 1] - lat[seg_idx]) * frac
    out_lon[:-1] = lon[seg_idx] + (lon[seg_idx + 1] - lon[seg_idx]) * frac
    out_cum[:-1] = cum[seg_idx] + seg[seg_idx] * frac
    out_lat[-1], out_lon[-1], out_cum[-1] = lat[-1], lon[-1], cum[-1]
    return out_lat, out_lon, out_cum


def decode_polyline(encoded: str, precision: int = 5) -> np.ndarray:
    """Decode a Google/OSRM encoded polyline into an (N, 2) array of [lat, lon].

    Fully vectorised (a cross-country route has ~35k vertices; a Python loop takes ~75 ms,
    this takes ~2 ms).
    """
    if not encoded:
        return np.empty((0, 2))
    chunks = np.frombuffer(encoded.encode("ascii"), dtype=np.uint8).astype(np.int64) - 63
    is_last = chunks < 0x20  # each value ends with a chunk that has the continuation bit clear
    value_id = np.concatenate(([0], np.cumsum(is_last)[:-1]))
    starts = np.flatnonzero(np.concatenate(([True], is_last[:-1])))
    pos_in_value = np.arange(len(chunks)) - starts[value_id]
    values = np.add.reduceat((chunks & 0x1F) << (5 * pos_in_value), starts)
    deltas = np.where(values & 1, ~(values >> 1), values >> 1)
    coords = np.cumsum(deltas[: len(deltas) // 2 * 2].reshape(-1, 2), axis=0)
    return coords / 10.0**precision


def simplify(points: np.ndarray, tolerance_deg: float) -> np.ndarray:
    """Ramer-Douglas-Peucker on [lat, lon] points (planar approximation; for display only)."""
    n = len(points)
    if n < 3:
        return points
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        seg = points[a + 1 : b]
        p, q = points[a], points[b]
        d = q - p
        norm = np.hypot(d[0], d[1])
        if norm == 0:
            dist = np.hypot(seg[:, 0] - p[0], seg[:, 1] - p[1])
        else:
            dist = np.abs(d[1] * (seg[:, 0] - p[0]) - d[0] * (seg[:, 1] - p[1])) / norm
        i = int(np.argmax(dist))
        if dist[i] > tolerance_deg:
            m = a + 1 + i
            keep[m] = True
            stack.append((a, m))
            stack.append((m, b))
    return points[keep]
