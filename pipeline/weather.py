#!/usr/bin/env python3
"""Fetch hourly NYC weather history from Open-Meteo (free, no API key).

    python pipeline/weather.py 2025-11-01 2026-10-31

Writes data/weather/hourly.parquet with one row per local (America/New_York)
hour, measured at a point in Midtown Manhattan. Times are local, matching
the trip data, so the two can be joined on the hour.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "weather" / "hourly.parquet"
API = "https://archive-api.open-meteo.com/v1/archive"
VARIABLES = [
    "temperature_2m",      # °C
    "apparent_temperature",
    "precipitation",       # mm in the hour (rain + snow water equivalent)
    "rain",
    "snowfall",            # cm
    "wind_speed_10m",      # km/h
    "weather_code",        # WMO code
]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("start", help="YYYY-MM-DD")
    p.add_argument("end", help="YYYY-MM-DD")
    args = p.parse_args()

    query = urllib.parse.urlencode({
        "latitude": 40.754,
        "longitude": -73.984,
        "start_date": args.start,
        "end_date": args.end,
        "hourly": ",".join(VARIABLES),
        "timezone": "America/New_York",
    })
    with urllib.request.urlopen(f"{API}?{query}", timeout=60) as resp:
        payload = json.load(resp)

    hourly = payload["hourly"]
    df = pd.DataFrame(hourly).rename(columns={"time": "hour"})
    df["hour"] = pd.to_datetime(df["hour"])
    # The fall-back DST hour appears twice; keep one row per local hour.
    df = df.drop_duplicates("hour").reset_index(drop=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(OUT, index=False)
    print(f"{len(df):,} hours {df.hour.min():%Y-%m-%d} – {df.hour.max():%Y-%m-%d} -> "
          f"{OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
