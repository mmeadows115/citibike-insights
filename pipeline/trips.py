#!/usr/bin/env python3
"""Download Citi Bike monthly trip history and convert it to Parquet.

    python pipeline/trips.py 2025-11 2026-10     # a range of months
    python pipeline/trips.py 2026-09             # one month
    python pipeline/trips.py --latest-year       # the latest 12 published months, but
                                                 # only if the station profiles lack one

For each month:
  1. download  https://s3.amazonaws.com/tripdata/YYYYMM-citibike-tripdata.zip
               -> raw/trips/            (skipped if already there)
  2. extract the CSV parts to a temp folder, load them with DuckDB using
     explicit column types, and write data/trips/month=YYYYMM/trips.parquet
  3. delete the extracted CSVs (and the zip, with --delete-zip)

Station ids are read as text on purpose: ids like "4404.10" would otherwise be
parsed as numbers and silently become 4404.1. They match `short_name` in the
GBFS station_information feed, not its UUID `station_id`.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "raw" / "trips"
OUT_DIR = ROOT / "data" / "trips"
URL = "https://s3.amazonaws.com/tripdata/{ym}-citibike-tripdata.zip"

CSV_COLUMNS = {
    "ride_id": "VARCHAR",
    "rideable_type": "VARCHAR",
    "started_at": "TIMESTAMP",  # local NYC time, no zone in the source
    "ended_at": "TIMESTAMP",
    "start_station_name": "VARCHAR",
    "start_station_id": "VARCHAR",
    "end_station_name": "VARCHAR",
    "end_station_id": "VARCHAR",
    "start_lat": "DOUBLE",
    "start_lng": "DOUBLE",
    "end_lat": "DOUBLE",
    "end_lng": "DOUBLE",
    "member_casual": "VARCHAR",
}


def months_between(start: str, end: str) -> list[str]:
    y, m = map(int, start.split("-"))
    ey, em = map(int, end.split("-"))
    out = []
    while (y, m) <= (ey, em):
        out.append(f"{y:04d}{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def latest_published() -> str:
    """The newest month Citi Bike has published, as YYYY-MM."""
    y, m = date.today().year, date.today().month
    for _ in range(4):
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        req = urllib.request.Request(URL.format(ym=f"{y:04d}{m:02d}"), method="HEAD",
                                     headers={"User-Agent": "citibike-insights"})
        try:
            urllib.request.urlopen(req, timeout=60).close()
            return f"{y:04d}-{m:02d}"
        except urllib.error.HTTPError as err:
            if err.code not in (403, 404):  # anything else is a real problem
                raise
    sys.exit("No trip file found for the last 4 months. Has Citi Bike moved them?")


def download(ym: str) -> Path:
    dest = RAW_DIR / f"{ym}-citibike-tripdata.zip"
    if dest.exists() and zipfile.is_zipfile(dest):
        return dest
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    print(f"  downloading {URL.format(ym=ym)}", flush=True)
    req = urllib.request.Request(URL.format(ym=ym), headers={"User-Agent": "citibike-insights"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as f:
        shutil.copyfileobj(resp, f, length=1 << 20)
    tmp.rename(dest)
    return dest


def convert(ym: str, zip_path: Path) -> Path:
    out = OUT_DIR / f"month={ym}" / "trips.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_suffix(".parquet.partial")
    with tempfile.TemporaryDirectory(dir=RAW_DIR) as tmp:
        with zipfile.ZipFile(zip_path) as z:
            parts = [n for n in z.namelist()
                     if n.lower().endswith(".csv") and not n.startswith("__MACOSX")]
            for name in parts:
                z.extract(name, tmp)
        csvs = [str(Path(tmp) / n) for n in parts]
        con = duckdb.connect()
        con.execute(
            f"""
            COPY (
                SELECT *,
                       epoch(ended_at - started_at)::INTEGER AS duration_s
                FROM read_csv(?, header = true, columns = {CSV_COLUMNS!r},
                              union_by_name = true)
                ORDER BY started_at
            ) TO '{partial}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 500000)
            """,
            [csvs],
        )
        partial.rename(out)  # only a finished file gets the real name
        rows = con.execute(f"SELECT count(*) FROM '{out}'").fetchone()[0]
    print(f"  {ym}: {rows:,} trips -> {out.relative_to(ROOT)} "
          f"({out.stat().st_size / 1e6:.0f} MB)", flush=True)
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("start", nargs="?", help="first month, YYYY-MM")
    p.add_argument("end", nargs="?", help="last month, YYYY-MM (default: same as start)")
    p.add_argument("--latest-year", action="store_true",
                   help="the latest 12 published months, unless the station profiles have them")
    p.add_argument("--delete-zip", action="store_true", help="remove each zip after converting")
    p.add_argument("--force", action="store_true", help="rebuild Parquet even if it exists")
    args = p.parse_args()

    if args.latest_year:
        args.end = latest_published()
        y, m = map(int, args.end.split("-"))
        args.start = f"{y:04d}-01" if m == 12 else f"{y - 1:04d}-{m + 1:02d}"
        profiles = ROOT / "outputs" / "station_profiles.json"
        if profiles.exists() and json.loads(profiles.read_text())["meta"]["period"][1][:7] >= args.end:
            print(f"Station profiles already include {args.end}, the latest month published.")
            return 0
        print(f"New month published: {args.end}. Getting {args.start} to {args.end}.")
    elif not args.start:
        p.error("give a start month, or --latest-year")

    for ym in months_between(args.start, args.end or args.start):
        out = OUT_DIR / f"month={ym}" / "trips.parquet"
        if out.exists() and not args.force:
            print(f"  {ym}: already converted", flush=True)
            continue
        zip_path = download(ym)
        convert(ym, zip_path)
        if args.delete_zip:
            zip_path.unlink()
    return 0


if __name__ == "__main__":
    sys.exit(main())
