#!/usr/bin/env python3
"""Snapshot Citi Bike station availability from the public GBFS feed.

Each run fetches station_status and appends one row per station to an
hourly gzipped CSV (UTC hours). Station metadata (station_information:
names, coordinates, capacity) is saved once per UTC day.

Local mode (default): files accumulate under --out.

Release mode (--release): files are stored as assets on a monthly GitHub
Release named snapshots-YYYY-MM, so the data never bloats git history.
Requires the `gh` CLI with a token that can write releases (GH_TOKEN).

Standard library only, so it runs on a bare GitHub Actions runner.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

GBFS_BASE = "https://gbfs.lyft.com/gbfs/2.3/bkn/en"
STATUS_URL = f"{GBFS_BASE}/station_status.json"
INFO_URL = f"{GBFS_BASE}/station_information.json"

COLUMNS = [
    "snapshot_ts",  # feed-level last_updated, epoch seconds UTC
    "station_id",
    "num_bikes_available",  # includes e-bikes
    "num_ebikes_available",
    "num_bikes_disabled",
    "num_docks_available",
    "num_docks_disabled",
    "is_installed",
    "is_renting",
    "is_returning",
    "last_reported",  # station-level, epoch seconds UTC
]


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def fetch(url: str, attempts: int = 3) -> bytes:
    for i in range(attempts):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "citibike-insights-collector"}
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read()
        except Exception as exc:  # network blips are common; retry
            if i == attempts - 1:
                raise
            log(f"fetch failed ({exc}); retrying")
            time.sleep(5 * (i + 1))
    raise AssertionError("unreachable")


def status_rows(payload: dict) -> tuple[int, list[list]]:
    snapshot_ts = int(payload["last_updated"])
    rows = []
    for s in payload["data"]["stations"]:
        row = [snapshot_ts] + [s.get(col, "") for col in COLUMNS[1:]]
        rows.append(row)
    return snapshot_ts, rows


def append_rows(path: Path, snapshot_ts: int, rows: list[list]) -> bool:
    """Append rows to a gzipped CSV. Returns False if this snapshot is already in it."""
    existing = gzip.decompress(path.read_bytes()).decode() if path.exists() else ""
    if existing:
        last_line = existing.rstrip("\n").rsplit("\n", 1)[-1]
        if last_line.startswith(f"{snapshot_ts},"):
            return False

    buf = io.StringIO()
    buf.write(existing)
    writer = csv.writer(buf, lineterminator="\n")
    if not existing:
        writer.writerow(COLUMNS)
    writer.writerows(rows)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(buf.getvalue().encode(), mtime=0))
    return True


# --- GitHub Release storage -------------------------------------------------


def gh(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=check)


def release_assets(tag: str) -> set[str]:
    """Return asset names on the release, creating the release if needed."""
    view = gh("release", "view", tag, "--json", "assets", "--jq", ".assets[].name", check=False)
    if view.returncode == 0:
        return set(view.stdout.split())
    log(f"creating release {tag}")
    gh(
        "release", "create", tag,
        "--title", f"Station snapshots {tag.removeprefix('snapshots-')}",
        "--notes", "Citi Bike GBFS station_status snapshots (hourly .csv.gz, UTC) "
                   "and daily station_information. Data © Lyft Bikes and Scooters, LLC.",
        "--prerelease",
    )
    return set()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=Path("data"), help="local working directory")
    parser.add_argument("--release", action="store_true", help="store files on GitHub Releases")
    args = parser.parse_args()

    snapshot_ts, rows = status_rows(json.loads(fetch(STATUS_URL)))
    when = datetime.fromtimestamp(snapshot_ts, tz=timezone.utc)
    status_name = f"station_status_{when:%Y-%m-%dT%H}.csv.gz"
    info_name = f"station_information_{when:%Y-%m-%d}.json.gz"
    status_path = args.out / status_name
    info_path = args.out / info_name
    args.out.mkdir(parents=True, exist_ok=True)

    assets: set[str] = set()
    tag = f"snapshots-{when:%Y-%m}"
    if args.release:
        assets = release_assets(tag)
        if status_name in assets:
            gh("release", "download", tag, "--pattern", status_name,
               "--dir", str(args.out), "--clobber")

    if not append_rows(status_path, snapshot_ts, rows):
        log(f"snapshot {snapshot_ts} already recorded; nothing to do")
        return 0
    log(f"{when:%Y-%m-%d %H:%M:%S}Z: {len(rows)} stations -> {status_name}")

    need_info = info_name not in assets if args.release else not info_path.exists()
    if need_info:
        info_path.write_bytes(gzip.compress(fetch(INFO_URL), mtime=0))
        log(f"saved {info_name}")

    if args.release:
        gh("release", "upload", tag, str(status_path), "--clobber")
        if need_info:
            gh("release", "upload", tag, str(info_path), "--clobber")
        log(f"uploaded to release {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
