#!/usr/bin/env python3
"""Pull station snapshots from Cloudflare R2 into local Parquet for analysis.

    python pipeline/snapshots.py                 # sync every day not yet synced
    python pipeline/snapshots.py --days 35       # only the latest 35 days
    python pipeline/snapshots.py --source DIR    # read a local copy instead of R2

The collector Worker (collector/) writes one CSV per snapshot to R2:
    station_status/date=YYYY-MM-DD/HHMMSS.csv
    station_information/date=YYYY-MM-DD.json

This script writes:
    data/snapshots/date=YYYY-MM-DD/station_status.parquet   one file per UTC day
    data/snapshots/stations.parquet                          latest station list,
        including short_name, the id the trip data uses

Finished days are synced once. Today (UTC), and any day that was still in
progress at the last sync, is refreshed.

Credentials come from environment variables or a .env file at the repo root
(see .env.example). Use an R2 API token with read-only access.
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "data" / "snapshots"

STATUS_COLUMNS = {
    "snapshot_ts": "BIGINT",
    "station_id": "VARCHAR",
    "num_bikes_available": "INTEGER",
    "num_ebikes_available": "INTEGER",
    "num_bikes_disabled": "INTEGER",
    "num_docks_available": "INTEGER",
    "num_docks_disabled": "INTEGER",
    "is_installed": "INTEGER",
    "is_renting": "INTEGER",
    "is_returning": "INTEGER",
    "last_reported": "BIGINT",
}


def load_env() -> None:
    """Read KEY=VALUE lines from .env into os.environ (without overriding)."""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def connect_r2(con: duckdb.DuckDBPyConnection) -> str:
    load_env()
    missing = [k for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY")
               if not os.environ.get(k)]
    if missing:
        sys.exit(f"Missing {', '.join(missing)}. Copy .env.example to .env and fill it in.")
    con.execute("INSTALL httpfs; LOAD httpfs;")
    con.execute("SET threads = 16")  # thousands of small files: mostly waiting on the network
    con.execute(f"""
        CREATE SECRET r2 (
            TYPE r2,
            KEY_ID '{os.environ["R2_ACCESS_KEY_ID"]}',
            SECRET '{os.environ["R2_SECRET_ACCESS_KEY"]}',
            ACCOUNT_ID '{os.environ["R2_ACCOUNT_ID"]}'
        )
    """)
    return f"r2://{os.environ.get('R2_BUCKET', 'citibike-snapshots')}"


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--source", help="local folder laid out like the bucket (skips R2)")
    p.add_argument("--days", type=int, help="only sync this many of the latest days")
    args = p.parse_args()

    con = duckdb.connect()
    base = str(Path(args.source).resolve()) if args.source else connect_r2(con)

    files = [r[0] for r in con.execute(
        f"SELECT file FROM glob('{base}/station_status/date=*/*.csv')").fetchall()]
    days: dict[str, list[str]] = {}
    for f in files:
        day = f.split("date=")[1][:10]
        days.setdefault(day, []).append(f)
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    print(f"{len(files):,} snapshots across {len(days)} day(s) in {base}")
    if args.days:
        oldest = (now - timedelta(days=args.days)).strftime("%Y-%m-%d")
        days = {d: f for d, f in days.items() if d >= oldest}

    for day in sorted(days):
        out = OUT_DIR / f"date={day}" / "station_status.parquet"
        # Skip a finished day only if every snapshot made it in. A day synced while
        # it was still in progress is incomplete and has to be rebuilt.
        if out.exists() and day < today:
            have = con.execute(
                f"SELECT count(DISTINCT snapshot_ts) FROM '{out}'").fetchone()[0]
            if have >= len(days[day]):
                continue
        out.parent.mkdir(parents=True, exist_ok=True)
        partial = out.with_suffix(".parquet.partial")
        con.execute(f"""
            COPY (
                SELECT DISTINCT * FROM read_csv(?, header = true, columns = {STATUS_COLUMNS!r})
                ORDER BY snapshot_ts, station_id
            ) TO '{partial}' (FORMAT parquet, COMPRESSION zstd)
        """, [days[day]])
        partial.rename(out)
        n = con.execute(f"SELECT count(DISTINCT snapshot_ts) FROM '{out}'").fetchone()[0]
        print(f"  {day}: {n} snapshots -> {out.relative_to(ROOT)}")

    info = sorted(r[0] for r in con.execute(
        f"SELECT file FROM glob('{base}/station_information/date=*.json')").fetchall())
    if info:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        con.execute(f"""
            COPY (
                SELECT s.station_id, s.short_name, s.name, s.lat, s.lon, s.capacity, s.region_id
                FROM (SELECT unnest(data.stations) AS s FROM read_json(?, maximum_object_size = 67108864))
            ) TO '{OUT_DIR / "stations.parquet"}' (FORMAT parquet)
        """, [info[-1]])
        print(f"  station list from {info[-1].rsplit('/', 1)[-1]} -> data/snapshots/stations.parquet")

    report_gaps(con)
    return 0


def report_gaps(con: duckdb.DuckDBPyConnection) -> None:
    """Flag missed collector runs: consecutive snapshots more than 9 minutes apart.

    Runs are every 5 minutes and the feed refreshes about every minute, so
    normal gaps are 4–6 minutes. A run that fails (for example by going over
    the free plan's 10 ms CPU limit) shows up here as a ~10-minute gap.
    """
    files = OUT_DIR / "date=*" / "station_status.parquet"
    if not list(OUT_DIR.glob("date=*/station_status.parquet")):
        return
    rows = con.execute(f"""
        WITH snaps AS (
            SELECT DISTINCT snapshot_ts FROM read_parquet('{files}')
        ), gaps AS (
            SELECT snapshot_ts,
                   snapshot_ts - lag(snapshot_ts) OVER (ORDER BY snapshot_ts) AS gap_s
            FROM snaps
        )
        SELECT strftime(to_timestamp(snapshot_ts) AT TIME ZONE 'UTC', '%Y-%m-%d') AS day,
               count(*) AS snapshots,
               coalesce(max(gap_s), 0) / 60 AS longest_gap_min,
               count(*) FILTER (WHERE gap_s > 540) AS missed
        FROM gaps GROUP BY 1 ORDER BY 1
    """).fetchall()
    print("\nCoverage (UTC days; a full day has 288 snapshots):")
    for day, n, longest, missed in rows:
        flag = f"  ⚠ {missed} gap(s) over 9 min" if missed else ""
        print(f"  {day}: {n:>3} snapshots, longest gap {longest:4.1f} min{flag}")


if __name__ == "__main__":
    sys.exit(main())
