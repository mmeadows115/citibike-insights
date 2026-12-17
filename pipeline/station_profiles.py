#!/usr/bin/env python3
"""Build per-station hourly demand profiles from the trip Parquet files.

    python pipeline/station_profiles.py

Reads data/trips/*/trips.parquet and the live GBFS station list, and writes
two small JSON files the web app can load directly:

outputs/stations.json
    One entry per station: id (= GBFS short_name), name, lat, lng, capacity,
    whether it is in the live feed today, average daily departures and
    arrivals, and the weekday rush-hour net flow (arrivals - departures):
      am_net  07:00-09:59   negative = drains (hard to find a bike)
      pm_net  16:00-18:59   positive = fills (hard to find a dock)

outputs/station_profiles.json
    For each station and day type (weekday / weekend), 24 hourly averages of
    departures and arrivals per day.

Caveat: trips only show *successful* rentals and returns. An empty station
records zero departures however many people wanted a bike, and rebalancing
vans move bikes without creating trips. Snapshots of station status are
needed to measure availability directly.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
TRIPS = ROOT / "data" / "trips" / "*" / "trips.parquet"
OUT_DIR = ROOT / "outputs"
INFO_URL = "https://gbfs.lyft.com/gbfs/2.3/bkn/en/station_information.json"

# Trips shorter than a minute are mostly re-docks; longer than 3 hours are
# mostly lost or unreturned bikes. Both distort demand.
MIN_DURATION_S = 60
MAX_DURATION_S = 3 * 3600


def live_stations() -> list[dict]:
    req = urllib.request.Request(INFO_URL, headers={"User-Agent": "citibike-insights"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        stations = json.load(resp)["data"]["stations"]
    return [
        {"id": s["short_name"], "name": s["name"], "lat": s["lat"], "lng": s["lon"],
         "capacity": s.get("capacity")}
        for s in stations
    ]


def main() -> int:
    con = duckdb.connect()
    # Analysis window = the whole months that were loaded. Monthly files also
    # hold a few rides that started late on the previous month's last day;
    # keeping them would add a near-empty day and skew per-day averages.
    lo, hi = con.execute(f"""
        SELECT strptime(min(month)::VARCHAR, '%Y%m'),
               strptime(max(month)::VARCHAR, '%Y%m') + INTERVAL 1 MONTH
        FROM read_parquet('{TRIPS}', hive_partitioning = true)
    """).fetchone()
    con.execute(f"""
        CREATE TEMP VIEW trips AS
        SELECT * FROM read_parquet('{TRIPS}', hive_partitioning = true)
        WHERE duration_s BETWEEN {MIN_DURATION_S} AND {MAX_DURATION_S}
          AND started_at >= '{lo}' AND started_at < '{hi}'
    """)
    con.execute(f"""
        CREATE TEMP TABLE events AS
        SELECT start_station_id AS station_id, started_at AS ts, 1 AS dep, 0 AS arr
        FROM trips WHERE start_station_id IS NOT NULL
        UNION ALL
        SELECT end_station_id, ended_at, 0, 1
        FROM trips WHERE end_station_id IS NOT NULL AND ended_at < '{hi}'
    """)
    # dayofweek: Sunday = 0, Saturday = 6. Holidays count as weekdays for now.
    con.execute("""
        CREATE TEMP TABLE events_typed AS
        SELECT *, CASE WHEN dayofweek(ts) IN (0, 6) THEN 'weekend' ELSE 'weekday' END AS day_type,
               hour(ts) AS h
        FROM events
    """)
    day_counts = dict(con.execute("""
        SELECT day_type, count(DISTINCT CAST(ts AS DATE)) FROM events_typed GROUP BY 1
    """).fetchall())
    period = con.execute("SELECT min(ts)::DATE, max(ts)::DATE FROM events_typed").fetchone()
    n_days = sum(day_counts.values())

    # Hourly averages per station and day type
    rows = con.execute("""
        SELECT station_id, day_type, h, sum(dep) AS dep, sum(arr) AS arr
        FROM events_typed GROUP BY ALL
    """).fetchall()
    profiles: dict[str, dict] = {}
    for sid, day_type, h, dep, arr in rows:
        p = profiles.setdefault(sid, {
            t: {"dep": [0.0] * 24, "arr": [0.0] * 24} for t in ("weekday", "weekend")
        })
        p[day_type]["dep"][h] = round(dep / day_counts[day_type], 2)
        p[day_type]["arr"][h] = round(arr / day_counts[day_type], 2)

    # Station metadata: live feed first, trip data for stations no longer listed
    live = {s["id"]: s for s in live_stations()}
    from_trips = con.execute("""
        SELECT start_station_id, mode(start_station_name), median(start_lat), median(start_lng)
        FROM trips WHERE start_station_id IS NOT NULL GROUP BY 1
    """).fetchall()
    trip_meta = {sid: {"id": sid, "name": name, "lat": lat, "lng": lng, "capacity": None}
                 for sid, name, lat, lng in from_trips}

    stations = []
    for sid, p in profiles.items():
        meta = live.get(sid) or trip_meta.get(sid)
        if meta is None:
            continue  # arrivals only, at a station we have no location for
        wd = p["weekday"]
        stations.append({
            **meta,
            "lat": round(meta["lat"], 6),
            "lng": round(meta["lng"], 6),
            "active": sid in live,
            "dep_per_day": round(sum(sum(p[t]["dep"]) * day_counts[t] for t in p) / n_days, 1),
            "arr_per_day": round(sum(sum(p[t]["arr"]) * day_counts[t] for t in p) / n_days, 1),
            "am_net": round(sum(wd["arr"][h] - wd["dep"][h] for h in range(7, 10)), 1),
            "pm_net": round(sum(wd["arr"][h] - wd["dep"][h] for h in range(16, 19)), 1),
        })
    stations.sort(key=lambda s: -(s["dep_per_day"] + s["arr_per_day"]))
    kept = {s["id"] for s in stations}

    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "period": [str(period[0]), str(period[1])],
        "days": day_counts,
        "filters": {"min_duration_s": MIN_DURATION_S, "max_duration_s": MAX_DURATION_S},
        "source": "Citi Bike trip data, Lyft Bikes and Scooters, LLC",
    }
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "stations.json").write_text(
        json.dumps({"meta": meta, "stations": stations}, separators=(",", ":")))
    (OUT_DIR / "station_profiles.json").write_text(
        json.dumps({"meta": meta, "profiles": {k: v for k, v in profiles.items() if k in kept}},
                   separators=(",", ":")))

    active = sum(s["active"] for s in stations)
    print(f"{len(stations):,} stations ({active:,} in live feed), "
          f"{period[0]} – {period[1]}, {day_counts}")
    for name in ("stations.json", "station_profiles.json"):
        print(f"  outputs/{name}: {(OUT_DIR / name).stat().st_size / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
