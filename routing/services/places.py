"""Offline US place gazetteer: resolves "City, ST" to a lat/lon without any API call.

The gazetteer (data/us_places.csv) is generated once from the public-domain US Census
Gazetteer files by ``manage.py build_places``. It is used both to geocode the fuel
stations at import time and to geocode the API's start/finish inputs at request time.
"""

from __future__ import annotations

import csv
import difflib
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from django.conf import settings

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_BY_NAME = {name.lower(): code for code, name in US_STATES.items()}

# Census legal/statistical area suffixes that are not part of the everyday town name.
_SUFFIXES = (
    "city and borough", "consolidated government (balance)", "metropolitan government (balance)",
    "unified government (balance)", "metro government (balance)", "consolidated government",
    "metropolitan government", "metro government", "unified government", "urban county",
    "charter township", "unorganized territory", "municipality", "plantation", "reservation", "township", "comunidad",
    "zona urbana", "borough", "village", "location", "purchase", "city", "town", "grant",
    "gore", "cdp", "ccd", "corporation",
)
_SUFFIX_RE = re.compile(r"\s+(?:%s)$" % "|".join(re.escape(s) for s in _SUFFIXES))

_TOKEN_ALIASES = {
    "st": "saint", "ste": "sainte", "ft": "fort", "mt": "mount", "mtn": "mountain",
    "pt": "point", "jct": "junction", "spgs": "springs", "spg": "springs", "hts": "heights",
    "vlg": "village", "lk": "lake", "cty": "city", "is": "island", "bch": "beach",
}
_LEADING_DIRECTIONS = {"n": "north", "s": "south", "e": "east", "w": "west"}


def normalize_name(name: str) -> str:
    """Lowercase, drop punctuation and expand common abbreviations (St -> saint, Ft -> fort...)."""
    name = name.lower().replace("&", " and ")
    name = re.sub(r"[.'`’]", "", name)
    name = re.sub(r"[^a-z0-9]+", " ", name).strip()
    tokens = name.split()
    if not tokens:
        return ""
    if tokens[0] in _LEADING_DIRECTIONS and len(tokens) > 1:
        tokens[0] = _LEADING_DIRECTIONS[tokens[0]]
    tokens = [_TOKEN_ALIASES.get(t, t) for t in tokens]
    return " ".join(tokens)


def gazetteer_aliases(census_name: str) -> list[str]:
    """Normalized lookup keys for a Census NAME such as 'Nashville-Davidson metropolitan
    government (balance)' -> ['nashville davidson', 'nashville', 'davidson']."""
    # Strip "(balance)" and then exactly one legal suffix, so "Bay City city" -> "bay city".
    base = re.sub(r"\s*\(balance\)$", "", census_name.strip().lower())
    base = _SUFFIX_RE.sub("", base).strip()
    keys = [normalize_name(base)]
    # "Boise City" is usually just "Boise"; "Amite City" -> "Amite"; "Bridgewater Town" -> ...
    trimmed = re.sub(r"\s+(city|town|village)$", "", keys[0])
    if trimmed and trimmed != keys[0]:
        keys.append(trimmed)
    for part in re.split(r"[-/]", base):
        part_key = normalize_name(part)
        if part_key and part_key not in keys:
            keys.append(part_key)
    return [k for k in keys if k]


@dataclass(frozen=True)
class Place:
    name: str
    state: str
    lat: float
    lon: float


class Gazetteer:
    def __init__(self, rows: list[dict]):
        # Rows are pre-sorted by priority (incorporated place > CDP > county subdivision),
        # so the first key we see for a (state, name) wins.
        self._by_state: dict[str, dict[str, Place]] = {}
        for row in rows:
            place = Place(row["name"], row["state"], float(row["lat"]), float(row["lon"]))
            bucket = self._by_state.setdefault(row["state"], {})
            bucket.setdefault(row["key"], place)

    def lookup(self, city: str, state: str, fuzzy: bool = True) -> Place | None:
        state = state.strip().upper()
        bucket = self._by_state.get(state)
        if not bucket:
            return None
        key = normalize_name(city)
        if key in bucket:
            return bucket[key]
        # Tolerate spacing variants ("Mc Lean" vs "McLean", "De Forest" vs "DeForest").
        squashed = key.replace(" ", "")
        for k, place in bucket.items():
            if k.replace(" ", "") == squashed:
                return place
        if fuzzy:
            match = difflib.get_close_matches(key, bucket.keys(), n=1, cutoff=0.88)
            if match:
                return bucket[match[0]]
        return None


def places_csv_path() -> Path:
    return Path(settings.DATA_DIR) / "us_places.csv"


def overrides_csv_path() -> Path:
    return Path(settings.DATA_DIR) / "geocode_overrides.csv"


@lru_cache(maxsize=1)
def get_gazetteer() -> Gazetteer:
    with open(places_csv_path(), newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    # Hand-checked / one-off geocoded towns that the Census files don't name
    # (unincorporated truck-stop towns such as Breezewood, PA). Census rows win on conflict.
    if overrides_csv_path().exists():
        with open(overrides_csv_path(), newline="", encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                rows.append(
                    {"state": r["state"], "key": normalize_name(r["city"]), "name": r["city"],
                     "lat": r["lat"], "lon": r["lon"]}
                )
    return Gazetteer(rows)


_LATLON_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_state(text: str) -> str | None:
    text = text.strip().rstrip(".")
    if text.upper() in US_STATES:
        return text.upper()
    text = re.sub(r"\s+(usa|us|united states)$", "", text.lower()).strip()
    return STATE_BY_NAME.get(text)


def parse_city_state(text: str) -> tuple[str, str] | None:
    """'Chicago, IL' / 'Chicago, Illinois' / 'Chicago, IL, USA' -> ('Chicago', 'IL')."""
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if parts and parts[-1].lower() in {"usa", "us", "united states", "united states of america"}:
        parts = parts[:-1]
    if len(parts) < 2:
        return None
    state = parse_state(parts[-1])
    if not state:
        # "Chicago IL" style fallback in the last part, e.g. "Chicago, IL 60601"
        m = re.match(r"^([A-Za-z]{2})\s+\d{5}(?:-\d{4})?$", parts[-1])
        state = m.group(1).upper() if m and m.group(1).upper() in US_STATES else None
    if not state:
        return None
    return parts[-2], state


def parse_latlon(text: str) -> tuple[float, float] | None:
    m = _LATLON_RE.match(text)
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return lat, lon
