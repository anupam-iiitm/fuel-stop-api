"""One-off: geocode the few station towns the Census gazetteer doesn't name, via Nominatim.

Results are appended to data/geocode_overrides.csv (committed), so this never runs at
request time and normally never needs to run again. Respects Nominatim's 1 request/second
usage policy.
"""

import csv
import time
from pathlib import Path

import requests
from django.conf import settings
from django.core.management.base import BaseCommand

from routing.services.places import US_STATES, get_gazetteer, overrides_csv_path


class Command(BaseCommand):
    help = "Geocode station towns missing from the Census gazetteer using Nominatim (1 req/s)."

    def add_arguments(self, parser):
        parser.add_argument("csv_path", nargs="?", default=str(Path(settings.DATA_DIR) / "fuel-prices.csv"))

    def handle(self, *args, csv_path, **options):
        gaz = get_gazetteer()
        missing = set()
        with open(csv_path, newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                state = row["State"].strip().upper()
                city = row["City"].strip()
                if state in US_STATES and gaz.lookup(city, state, fuzzy=False) is None:
                    missing.add((city, state))
        self.stdout.write(f"{len(missing)} towns not in gazetteer; querying Nominatim...")

        cfg = settings.FUEL_ROUTE
        session = requests.Session()
        session.headers["User-Agent"] = cfg["HTTP_USER_AGENT"]
        path = overrides_csv_path()
        new_file = not path.exists()
        found = 0
        with open(path, "a", newline="", encoding="utf-8") as out:
            writer = csv.DictWriter(out, fieldnames=["city", "state", "lat", "lon", "source"])
            if new_file:
                writer.writeheader()
            for city, state in sorted(missing):
                resp = session.get(
                    f"{cfg['NOMINATIM_URL']}/search",
                    params={"city": city, "state": US_STATES[state], "country": "USA",
                            "format": "jsonv2", "limit": 1},
                    timeout=15,
                )
                time.sleep(1.1)
                hits = resp.json() if resp.ok else []
                if not hits:
                    self.stdout.write(self.style.WARNING(f"  not found: {city}, {state}"))
                    continue
                writer.writerow({"city": city, "state": state, "lat": round(float(hits[0]["lat"]), 6),
                                 "lon": round(float(hits[0]["lon"]), 6),
                                 "source": "nominatim: " + hits[0].get("display_name", "")[:120]})
                found += 1
        get_gazetteer.cache_clear()
        self.stdout.write(self.style.SUCCESS(f"Geocoded {found}/{len(missing)} towns -> {path}"))
