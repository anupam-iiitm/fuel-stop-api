"""Build data/us_places.csv from the US Census Gazetteer files (run once, offline after that).

Download (public domain) into data/raw/ first:
  https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_place_national.zip
  https://www2.census.gov/geo/docs/maps-data/data/gazetteer/2024_Gazetteer/2024_Gaz_cousubs_national.zip
"""

import csv
import zipfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from routing.services.places import US_STATES, gazetteer_aliases, places_csv_path

SOURCES = [
    # (file stem, priority function(row) -> int; lower is better)
    ("2024_Gaz_place_national", lambda r: 0 if r.get("FUNCSTAT") == "A" else 1),
    ("2024_Gaz_cousubs_national", lambda r: 2),
]


def _read_gazetteer(raw_dir: Path, stem: str):
    txt = raw_dir / f"{stem}.txt"
    if txt.exists():
        fh = open(txt, encoding="latin-1", newline="")
    else:
        zpath = raw_dir / f"{stem}.zip"
        if not zpath.exists():
            raise CommandError(f"Missing {txt} (or {zpath}). See this command's docstring.")
        import io

        zf = zipfile.ZipFile(zpath)
        fh = io.TextIOWrapper(zf.open(zf.namelist()[0]), encoding="latin-1", newline="")
    with fh:
        reader = csv.DictReader(fh, delimiter="\t")
        reader.fieldnames = [f.strip() for f in reader.fieldnames]
        for row in reader:
            yield {k: (v or "").strip() for k, v in row.items() if k}


class Command(BaseCommand):
    help = "Build data/us_places.csv (normalized US town name -> lat/lon) from Census Gazetteer files."

    def add_arguments(self, parser):
        parser.add_argument("--raw-dir", default=str(Path(settings.DATA_DIR) / "raw"))

    def handle(self, *args, raw_dir, **options):
        raw = Path(raw_dir)
        rows = []
        for stem, priority in SOURCES:
            for r in _read_gazetteer(raw, stem):
                state = r["USPS"]
                if state not in US_STATES:  # skip Puerto Rico etc.
                    continue
                name = r["NAME"]
                if name.lower().startswith("county subdivisions not defined"):
                    continue
                for alias_rank, key in enumerate(gazetteer_aliases(name)):
                    rows.append(
                        {
                            "state": state,
                            "key": key,
                            "name": name,
                            "lat": round(float(r["INTPTLAT"]), 6),
                            "lon": round(float(r["INTPTLONG"]), 6),
                            "_rank": (priority(r), alias_rank),
                        }
                    )
        rows.sort(key=lambda r: (r["state"], r["key"], r["_rank"]))
        seen, out = set(), []
        for r in rows:
            k = (r["state"], r["key"])
            if k in seen:
                continue
            seen.add(k)
            out.append(r)
        dest = places_csv_path()
        with open(dest, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["state", "key", "name", "lat", "lon"], extrasaction="ignore")
            w.writeheader()
            w.writerows(out)
        self.stdout.write(self.style.SUCCESS(f"Wrote {len(out):,} place keys to {dest}"))
