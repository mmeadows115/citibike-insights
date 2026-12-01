# Citi Bike Insights

Analyzing Citi Bike usage patterns to help riders find a bike, or an open dock, when conditions are bad.

## Status

**Step 1: collecting station snapshots.** A scheduled GitHub Action records live availability for every station about every 10 minutes.

## Snapshot data

- **Source:** the public Citi Bike [GBFS](https://gbfs.citibikenyc.com/gbfs/2.3/gbfs.json) feed (`station_status`, `station_information`).
- **Collector:** [`collector/snapshot.py`](collector/snapshot.py) uses only the Python standard library.
- **Schedule:** [`.github/workflows/snapshot.yml`](.github/workflows/snapshot.yml) runs every 10 minutes (best effort) and can also be started by hand from the Actions tab.
- **Storage:** assets on a monthly GitHub Release (`snapshots-YYYY-MM`), so the data stays out of git history.
  - `station_status_YYYY-MM-DDTHH.csv.gz`: one row per station per snapshot, bucketed by UTC hour
  - `station_information_YYYY-MM-DD.json.gz`: raw station metadata (name, lat/lon, capacity), saved once per UTC day

### Columns (`station_status_*.csv.gz`)

| column | meaning |
|---|---|
| `snapshot_ts` | feed `last_updated`, epoch seconds UTC |
| `station_id` | GBFS station id (join to `station_information`) |
| `num_bikes_available` | rentable bikes, **including** e-bikes |
| `num_ebikes_available` | rentable e-bikes |
| `num_bikes_disabled` | broken or locked bikes at the dock |
| `num_docks_available` | open docks |
| `num_docks_disabled` | broken docks |
| `is_installed` / `is_renting` / `is_returning` | station flags (0/1) |
| `last_reported` | when the station last reported, epoch seconds UTC |

Times are in UTC. Convert to `America/New_York` for analysis.

### Download the data

```bash
gh release download snapshots-2026-12 --dir data/ --pattern 'station_status_*'
```

### Run the collector locally

```bash
python3 collector/snapshot.py --out data/
```

## Data license

Citi Bike data is provided by Lyft Bikes and Scooters, LLC under the [Citi Bike Data License Agreement](https://ride.citibikenyc.com/data-sharing-policy).
