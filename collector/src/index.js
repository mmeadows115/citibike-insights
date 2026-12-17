/**
 * Citi Bike station snapshot collector (Cloudflare Worker, cron-triggered).
 *
 * Every run fetches the public GBFS station_status feed and writes one CSV to
 * R2 with a row per station:
 *
 *   station_status/date=YYYY-MM-DD/HHMMSS.csv        (UTC, from the feed's last_updated)
 *
 * and, once per UTC day, the raw station_information feed (names, lat/lon, capacity):
 *
 *   station_information/date=YYYY-MM-DD.json
 *
 * The CSVs are left uncompressed on purpose: the free Workers plan allows 10 ms
 * of CPU per run, and gzip alone takes ~5 ms. Parsing and CSV building take ~3 ms.
 * pipeline/snapshots.py turns these files into Parquet for analysis.
 */

const FEED = "https://gbfs.lyft.com/gbfs/2.3/bkn/en";
const HEADERS = { "User-Agent": "citibike-insights-collector" };

// Same columns, same order as the original GitHub Actions collector.
const STATION_COLUMNS = [
  "station_id",
  "num_bikes_available", // includes e-bikes
  "num_ebikes_available",
  "num_bikes_disabled",
  "num_docks_available",
  "num_docks_disabled",
  "is_installed",
  "is_renting",
  "is_returning",
  "last_reported",
];
const CSV_HEADER = ["snapshot_ts", ...STATION_COLUMNS].join(",");

export default {
  async scheduled(controller, env, ctx) {
    const key = await saveStationStatus(env);
    await saveStationInformation(env, key.day);
    console.log(`saved ${key.path}`);
  },
};

async function saveStationStatus(env) {
  const res = await fetch(`${FEED}/station_status.json`, { headers: HEADERS });
  if (!res.ok) throw new Error(`station_status: HTTP ${res.status}`);
  const feed = await res.json();

  const ts = feed.last_updated; // epoch seconds, UTC
  const iso = new Date(ts * 1000).toISOString(); // 2026-12-05T21:05:00.000Z
  const day = iso.slice(0, 10);
  const path = `station_status/date=${day}/${iso.slice(11, 19).replaceAll(":", "")}.csv`;

  const lines = [CSV_HEADER];
  for (const s of feed.data.stations) {
    lines.push(ts + "," + STATION_COLUMNS.map((c) => s[c] ?? "").join(","));
  }
  // If the feed hasn't changed since the last run, this rewrites the same key
  // with the same content, so duplicates can't pile up.
  await env.SNAPSHOTS.put(path, lines.join("\n") + "\n", {
    httpMetadata: { contentType: "text/csv" },
  });
  return { day, path };
}

async function saveStationInformation(env, day) {
  const path = `station_information/date=${day}.json`;
  if (await env.SNAPSHOTS.head(path)) return;

  const res = await fetch(`${FEED}/station_information.json`, { headers: HEADERS });
  if (!res.ok) throw new Error(`station_information: HTTP ${res.status}`);
  // Stored as-is (no parsing), which keeps CPU time near zero.
  await env.SNAPSHOTS.put(path, await res.arrayBuffer(), {
    httpMetadata: { contentType: "application/json" },
  });
}
