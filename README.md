# Citi Bike Insights

Analyzing Citi Bike usage patterns to help riders find a bike, or an open dock, when conditions are bad.

## Status

1. **Collecting station snapshots.** A Cloudflare Worker records live availability for every station every 5 minutes (see below).
2. **Exploring trip history** (in progress). Pipeline and first analysis below.

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Analysis pipeline

| step | command | output |
|---|---|---|
| Trip history → Parquet | `.venv/bin/python pipeline/trips.py 2025-11 2026-10 --delete-zip` | `data/trips/month=YYYYMM/trips.parquet` (~160 MB/month) |
| Hourly weather | `.venv/bin/python pipeline/weather.py 2025-11-01 2026-10-31` | `data/weather/hourly.parquet` |
| Station profiles | `.venv/bin/python pipeline/station_profiles.py` | `outputs/stations.json`, `outputs/station_profiles.json` |
| Exploration | `.venv/bin/python analysis/01_trip_patterns.py` | figures in `analysis/figures/` |

`data/` and `raw/` are git-ignored and can always be rebuilt. `outputs/` is small and committed: it is what the web app will load.

Trip data station ids (e.g. `6257.03`) match `short_name` in GBFS `station_information`, not its UUID `station_id`.

## Snapshot data

- **Source:** the public Citi Bike [GBFS](https://gbfs.citibikenyc.com/gbfs/2.3/gbfs.json) feed (`station_status`, `station_information`).
- **Collector:** a Cloudflare Worker in [`collector/`](collector/src/index.js) that runs every 5 minutes on a cron trigger.
- **Storage:** the Cloudflare R2 bucket `citibike-snapshots`:
  - `station_status/date=YYYY-MM-DD/HHMMSS.csv`: one row per station per snapshot (UTC)
  - `station_information/date=YYYY-MM-DD.json`: raw station metadata (name, lat/lon, capacity), saved once per UTC day

The CSVs are uncompressed because the free Workers plan allows 10 ms of CPU per run, and gzip alone takes about 5 ms. That works out to about 1.5 GB a month, so R2's free 10 GB lasts about 6 months before old days need compacting.

### Columns (`station_status/*.csv`)

| column | meaning |
|---|---|
| `snapshot_ts` | feed `last_updated`, epoch seconds UTC |
| `station_id` | GBFS station UUID (join to `station_information` for `short_name`) |
| `num_bikes_available` | rentable bikes, **including** e-bikes |
| `num_ebikes_available` | rentable e-bikes |
| `num_bikes_disabled` | broken or locked bikes at the dock |
| `num_docks_available` | open docks |
| `num_docks_disabled` | broken docks |
| `is_installed` / `is_renting` / `is_returning` | station flags (0/1) |
| `last_reported` | when the station last reported, epoch seconds UTC |

Times are in UTC. Convert to `America/New_York` for analysis.

### Pull snapshots for analysis

Copy `.env.example` to `.env` and fill in a read-only R2 API token, then:

```bash
.venv/bin/python pipeline/snapshots.py
```

This writes one Parquet file per day to `data/snapshots/`, plus `data/snapshots/stations.parquet` with each station's `short_name`, the ID the trip data uses.

It finishes with a coverage report for each day. A gap over 9 minutes means a collector run was missed, for example because it went over the free plan's 10 ms CPU limit (runs measured 6–9 ms when it launched).

### Work on the collector

```bash
cd collector
npm install
npm run dev      # local run with simulated R2; trigger with: curl "http://localhost:8787/__scheduled"
npm run deploy   # publish to Cloudflare
npm run logs     # stream live logs from the deployed Worker
```

The first 9 snapshots (Dec 1–5, 2026) came from an earlier GitHub Actions collector. They're on the [`snapshots-2026-12`](https://github.com/mmeadows115/citibike-insights/releases/tag/snapshots-2026-12) release.

## Data license

Citi Bike data is provided by Lyft Bikes and Scooters, LLC under the [Citi Bike Data License Agreement](https://ride.citibikenyc.com/data-sharing-policy).
