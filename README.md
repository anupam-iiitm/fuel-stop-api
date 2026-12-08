# Fuel Route Planner API (Django 6.1)

Given a start and finish in the USA, returns the driving route, the cheapest places to
refuel along it (500-mile range, 10 mpg), the total fuel cost, and a map (GeoJSON in the
JSON response, plus an interactive Leaflet page).

**One external API call per request** (OSRM routing), and zero for a repeated route. All
geocoding of the 6.7k fuel stations is done once, offline, at import time.

## Quick start

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py load_fuel_prices          # geocodes + loads data/fuel-prices.csv
.venv\Scripts\python manage.py runserver
```

Then open:

* JSON: <http://127.0.0.1:8000/api/route/?start=New%20York,%20NY&finish=Los%20Angeles,%20CA>
* Map:  <http://127.0.0.1:8000/api/route/map/?start=New%20York,%20NY&finish=Los%20Angeles,%20CA>

`data/us_places.csv` and `data/geocode_overrides.csv` are committed, so the Census source
files are not needed to run. To rebuild them, see "Data pipeline" below.

## API

`GET /api/route/` or `POST /api/route/` (JSON body or form) with:

| param | required | meaning |
|---|---|---|
| `start`, `finish` | yes | `"City, ST"`, `"City, State"`, `"lat,lon"`, or any US address |
| `max_detour_miles` | no (5) | how far from the route a station's town may be |
| `start_fuel` | no (1.0) | starting tank fraction, 0–1 (1 = leave full) |
| `stop_penalty` | no (3) | dollars each extra stop "costs"; `0` = absolute cheapest plan |

Response (abridged):

```json
{
  "start":  {"query": "New York, NY", "label": "New York, NY", "lat": 40.69, "lon": -73.93, "source": "offline-gazetteer"},
  "finish": {"...": "..."},
  "vehicle": {"range_miles": 500, "mpg": 10, "tank_gallons": 50, "start_fuel_gallons": 50},
  "route":  {"distance_miles": 2810.5, "duration_hours": 50.31, "polyline": "...", "polyline_precision": 5},
  "fuel_stops": [
    {"stop": 1, "opis_id": 0, "name": "SHEETZ #639", "address": "...", "city": "Youngstown", "state": "OH",
     "lat": 41.1, "lon": -80.6, "price_per_gallon": 3.059, "route_mile": 396.1, "detour_miles": 3.8,
     "fuel_on_arrival_gallons": 10.4, "gallons": 36.5, "cost": 111.68}
  ],
  "summary": {"total_fuel_cost": 710.41, "total_gallons_purchased": 231.05, "total_gallons_used": 281.05,
              "number_of_stops": 6, "average_price_paid": 3.075, "stations_considered": 351,
              "stop_penalty": 3.0, "cheapest_possible": {"total_fuel_cost": 705.14, "number_of_stops": 15}},
  "map": {"type": "FeatureCollection", "features": ["route LineString", "start", "finish", "fuel stops"],
          "html_url": "http://.../api/route/map/?start=...&finish=..."},
  "meta": {"external_api_calls": {"routing": 1, "geocoding": 0}, "route_from_cache": false,
           "timings_ms": {"geocode_ms": 0.1, "routing_ms": 900, "optimize_ms": 15, "total_ms": 930}}
}
```

Errors: `400` bad input, `404` location not found / outside USA / no drivable route,
`422` no feasible fuel plan (a gap longer than 500 miles without a station near the
route; try a larger `max_detour_miles`), `502` upstream routing service unavailable.

## How it works

1. **Geocode inputs offline.** `"City, ST"` is looked up in a gazetteer built from the US
   Census Gazetteer (every incorporated place, CDP and county subdivision). `"lat,lon"` is
   used directly. Only a free-form address falls back to OSM Nominatim (one extra call).
2. **One routing call** to the free, key-less [OSRM](https://project-osrm.org) server
   (`overview=full`, encoded polyline). Responses are cached (6 h), so repeats make no call.
3. **Find stations near the route** in memory: the route is densified to sub-mile spacing,
   put in a KD-tree, and all stations (preloaded as numpy arrays) are queried for their
   nearest route point within `max_detour_miles`. That gives each station a route mile.
4. **Optimal refuelling** (`routing/services/optimizer.py`): the classic greedy for the gas
   station problem on a fixed path with partial fills. At each station, if a no-more-expensive
   station is reachable, buy just enough to get there; otherwise fill up and go to the
   cheapest station in range. The destination is a free "station", so you arrive empty.
   The test suite checks it against an exact dynamic program on 300 random routes.

   The plan with the lowest possible cost is often impractical. On New York → Los Angeles it
   makes 15 stops, several of them to buy about one gallon and save a few cents. So by
   default the API minimises `fuel cost + $3 × stops`. A numpy DP over (station, fuel
   level) solves this exactly in ~15 ms, and the chosen stops are then re-priced with the
   greedy. NY → LA comes out at 6 stops for $710.41 instead of 15 stops for $705.14. The
   response always includes `cheapest_possible` for comparison, and `stop_penalty=0`
   returns that plan instead.
5. **Cost** = Σ gallons bought × that station's price. Fuel already in the tank at the
   start (full by default) isn't counted as a purchase; `total_gallons_used` shows the whole
   trip's consumption, and `start_fuel=0.05` makes nearly all fuel bought on the way.

## Assumptions and limits

* The CSV has highway-exit addresses but no coordinates, so stations are placed at their
  **town's** centre. That is why the default corridor is 5 miles. The detour to the pump
  isn't added to fuel use.
* Canadian rows in the CSV are ignored (USA only). When an OPIS id is listed twice, its
  cheapest price is kept.
* The CSV's few towns that the Census files don't name (mostly unincorporated truck-stop
  towns like Breezewood, PA) were geocoded once with Nominatim; 4 more were set by hand
  (marked `manual (approx.)` in `data/geocode_overrides.csv`). All 6,626 US stations are
  placed.

## Performance (measured locally)

| request | time | external calls |
|---|---|---|
| new route, e.g. NY → LA (2,810 mi, 35k vertices) | ~1.7–2.0 s | 1 (OSRM, ~1.5 s of that) |
| same route again | ~30 ms | 0 |
| free-form street address input | +~1.5 s | +1 (Nominatim) |

Apart from the OSRM call, all work happens in memory: the gazetteer and station index
are preloaded at server start, the polyline is decoded with numpy, the station search uses
a KD-tree, and the processed route geometry is cached. The public OSRM demo server is
shared and rate-limited. For production, point `OSRM_URL` at a self-hosted OSRM (same API,
~10–50 ms per call). The cache is in-process LocMem; with several workers, use Redis.

## Data pipeline (only to rebuild the committed data files)

```powershell
# put 2024_Gaz_place_national.zip and 2024_Gaz_cousubs_national.zip from
# https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/ into data/raw/
.venv\Scripts\python manage.py build_places            # -> data/us_places.csv
.venv\Scripts\python manage.py geocode_missing_towns   # one-off Nominatim for ~100 unlisted towns
.venv\Scripts\python manage.py load_fuel_prices
```

## Tests

```powershell
.venv\Scripts\python manage.py test routing
```
