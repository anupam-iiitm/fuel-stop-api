import csv
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction

from routing.models import FuelStation
from routing.services.places import US_STATES, get_gazetteer
from routing.services.stations import invalidate_station_index


class Command(BaseCommand):
    help = "Import the OPIS fuel price CSV, geocode each station offline, and store it."

    def add_arguments(self, parser):
        parser.add_argument("csv_path", nargs="?", default=str(Path(settings.DATA_DIR) / "fuel-prices.csv"))

    def handle(self, *args, csv_path, **options):
        gaz = get_gazetteer()
        by_id: dict[int, dict] = {}
        skipped_non_us = 0
        unmatched: list[tuple[str, str]] = []

        with open(csv_path, newline="", encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                state = row["State"].strip().upper()
                if state not in US_STATES:
                    skipped_non_us += 1
                    continue
                opis_id = int(row["OPIS Truckstop ID"])
                price = Decimal(row["Retail Price"].strip())
                # The file repeats some stations (same OPIS id); keep the cheapest listing.
                current = by_id.get(opis_id)
                if current is not None and current["retail_price"] <= price:
                    continue
                city = row["City"].strip()
                place = gaz.lookup(city, state)
                if place is None:
                    unmatched.append((city, state))
                    continue
                rack = row.get("Rack ID", "").strip()
                by_id[opis_id] = dict(
                    opis_id=opis_id,
                    name=row["Truckstop Name"].strip(),
                    address=row["Address"].strip(),
                    city=city,
                    state=state,
                    rack_id=int(rack) if rack.isdigit() else None,
                    retail_price=price,
                    latitude=place.lat,
                    longitude=place.lon,
                    geocode_source=f"{place.name}, {place.state}",
                )

        with transaction.atomic():
            FuelStation.objects.all().delete()
            FuelStation.objects.bulk_create([FuelStation(**v) for v in by_id.values()], batch_size=1000)
        invalidate_station_index()

        self.stdout.write(self.style.SUCCESS(f"Loaded {len(by_id):,} US stations."))
        self.stdout.write(f"Skipped {skipped_non_us:,} non-US (Canadian) rows.")
        if unmatched:
            uniq = sorted(set(unmatched))
            self.stdout.write(self.style.WARNING(
                f"Could not geocode {len(unmatched):,} rows ({len(uniq)} towns): "
                + ", ".join(f"{c}/{s}" for c, s in uniq[:40]) + (" ..." if len(uniq) > 40 else "")
            ))
