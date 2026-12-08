"""The only code that talks to third-party APIs.

* Routing: OSRM (https://project-osrm.org) public server, free and key-less.
  Exactly one call per uncached route.
* Geocoding: only when an input is neither "lat,lon" nor a "City, ST" found in the offline
  gazetteer, fall back to OpenStreetMap Nominatim (free, key-less). Usually zero calls.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import requests
from django.conf import settings
from django.core.cache import cache

from .places import US_STATES, get_gazetteer, parse_city_state, parse_latlon

_local = threading.local()


def _session() -> requests.Session:
    # One keep-alive session per thread: skips TCP/TLS setup on repeated calls.
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.headers["User-Agent"] = settings.FUEL_ROUTE["HTTP_USER_AGENT"]
        _local.session = s
    return s


class ExternalServiceError(Exception):
    pass


class LocationNotFound(Exception):
    pass


# Contiguous US + Alaska bounding box (rough; driving routes can't reach Hawaii anyway).
def _in_usa(lat: float, lon: float) -> bool:
    return (24.0 <= lat <= 50.0 and -125.5 <= lon <= -66.5) or (51.0 <= lat <= 71.5 and -170.0 <= lon <= -129.0)


@dataclass
class ResolvedLocation:
    query: str
    label: str
    lat: float
    lon: float
    source: str  # "coordinates" | "offline-gazetteer" | "nominatim"

    def as_dict(self):
        return {"query": self.query, "label": self.label, "lat": self.lat, "lon": self.lon, "source": self.source}


def resolve_location(text: str, counter: dict) -> ResolvedLocation:
    text = (text or "").strip()
    if not text:
        raise LocationNotFound("Location is empty.")

    coords = parse_latlon(text)
    if coords:
        lat, lon = coords
        if not _in_usa(lat, lon):
            raise LocationNotFound(f"'{text}' is outside the USA.")
        return ResolvedLocation(text, f"{lat:.5f}, {lon:.5f}", lat, lon, "coordinates")

    cs = parse_city_state(text)
    # Only a bare "City, ST" is answered offline; a street address goes to the geocoder so
    # we don't silently collapse "1600 Pennsylvania Ave NW, Washington, DC" to the city.
    if cs and not _looks_like_street_address(text):
        place = get_gazetteer().lookup(*cs, fuzzy=False)
        if place:
            return ResolvedLocation(text, f"{cs[0]}, {cs[1]}", place.lat, place.lon, "offline-gazetteer")

    return _nominatim(text, counter)


def _looks_like_street_address(text: str) -> bool:
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if parts and parts[-1].lower() in {"usa", "us", "united states", "united states of america"}:
        parts = parts[:-1]
    return len(parts) > 2 or any(ch.isdigit() for ch in (parts[0] if parts else ""))


def _nominatim(text: str, counter: dict) -> ResolvedLocation:
    cache_key = "geocode:" + text.lower()
    hit = cache.get(cache_key)
    if hit:
        return ResolvedLocation(**hit)
    cfg = settings.FUEL_ROUTE
    counter["geocoding"] = counter.get("geocoding", 0) + 1
    try:
        resp = _session().get(
            f"{cfg['NOMINATIM_URL']}/search",
            params={"q": text, "countrycodes": "us", "format": "jsonv2", "limit": 1},
            timeout=10,
        )
        resp.raise_for_status()
        hits = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise ExternalServiceError(f"Geocoding service unavailable: {exc}") from exc
    if not hits:
        raise LocationNotFound(
            f"Could not find '{text}' in the USA. Try 'City, ST' (e.g. 'Dallas, TX') or 'lat,lon'."
        )
    lat, lon = float(hits[0]["lat"]), float(hits[0]["lon"])
    if not _in_usa(lat, lon):
        raise LocationNotFound(f"'{text}' is outside the USA.")
    loc = ResolvedLocation(text, hits[0].get("display_name", text), lat, lon, "nominatim")
    cache.set(cache_key, loc.__dict__, 60 * 60 * 24)
    return loc


@dataclass
class Route:
    distance_miles: float
    duration_seconds: float
    polyline: str  # Google encoded polyline, precision 5


def fetch_route(start: ResolvedLocation, finish: ResolvedLocation, counter: dict) -> tuple[Route, bool]:
    """Return (route, served_from_cache)."""
    key = f"route:{start.lat:.5f},{start.lon:.5f}:{finish.lat:.5f},{finish.lon:.5f}"
    hit = cache.get(key)
    if hit:
        return Route(**hit), True

    cfg = settings.FUEL_ROUTE
    url = (
        f"{cfg['OSRM_URL']}/route/v1/driving/"
        f"{start.lon:.6f},{start.lat:.6f};{finish.lon:.6f},{finish.lat:.6f}"
    )
    counter["routing"] = counter.get("routing", 0) + 1
    try:
        resp = _session().get(
            url,
            params={"overview": "full", "geometries": "polyline", "steps": "false", "alternatives": "false"},
            timeout=cfg["OSRM_TIMEOUT_SECONDS"],
        )
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        raise ExternalServiceError(f"Routing service unavailable: {exc}") from exc
    if data.get("code") != "Ok" or not data.get("routes"):
        if data.get("code") in {"NoRoute", "NoSegment"}:
            raise LocationNotFound(f"No drivable route found ({data.get('message', data.get('code'))}).")
        raise ExternalServiceError(f"Routing failed: {data.get('message') or data.get('code') or resp.status_code}")
    r = data["routes"][0]
    route = Route(distance_miles=r["distance"] / 1609.344, duration_seconds=r["duration"], polyline=r["geometry"])
    cache.set(key, route.__dict__)
    return route, False


__all__ = [
    "ExternalServiceError", "LocationNotFound", "ResolvedLocation", "Route",
    "fetch_route", "resolve_location", "US_STATES",
]
