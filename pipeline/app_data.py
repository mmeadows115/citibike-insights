#!/usr/bin/env python3
"""Pack everything the web app needs into one small file.

    python pipeline/app_data.py

Reads   outputs/station_profiles.json     typical hourly departures and arrivals
        outputs/availability_model.json   fitted by analysis/02_availability_backtest.py
        data/snapshots/stations.parquet   station list (names, locations, GBFS ids)
Writes  app/data/app.json

Rates are stored as whole numbers of rides per 10 hours, 96 per station:
24 weekday departures, 24 weekday arrivals, 24 weekend departures, 24 weekend
arrivals. ebike_pct is the percentage of the station's rides on e-bikes.
holidays lists the weekdays that use weekend rates. The live feed supplies the
bike, e-bike and dock counts in the browser.
"""
from __future__ import annotations

import gzip
import json
import sys
from datetime import date
from pathlib import Path

import duckdb

from day_types import weekend_like_holidays

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "app" / "data" / "app.json"


def main() -> int:
    source = json.loads((ROOT / "outputs" / "station_profiles.json").read_text())
    model = json.loads((ROOT / "outputs" / "availability_model.json").read_text())
    listed = duckdb.execute(f"""
        SELECT station_id, short_name, name, round(lat, 5), round(lon, 5), capacity
        FROM '{ROOT}/data/snapshots/stations.parquet' ORDER BY name
    """).fetchall()

    stations, without_history = [], 0
    for uuid, sid, name, lat, lng, capacity in listed:
        p = source["profiles"].get(sid)
        rates = ebike_pct = None
        if p:
            rates = [round(v * 10) for t in ("weekday", "weekend")
                     for k in ("dep", "arr") for v in p[t][k]]
            ebike_pct = round(p["ebike_share"] * 100)
        else:
            without_history += 1
        stations.append([uuid, name, lat, lng, capacity, rates, ebike_pct])

    payload = {
        "trips_period": source["meta"]["period"],
        "model": model,
        "holidays": [str(d) for d in weekend_like_holidays(date.today().year, date.today().year + 3)],
        "fields": ["id", "name", "lat", "lng", "capacity", "rates_x10", "ebike_pct"],
        "stations": stations,
    }
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    print(f"{len(stations):,} stations ({without_history} too new to have trip history) -> "
          f"{OUT.relative_to(ROOT)}: {len(text) / 1e6:.2f} MB, "
          f"{len(gzip.compress(text.encode())) / 1e6:.2f} MB gzipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
