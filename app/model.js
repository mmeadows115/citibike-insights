/**
 * Odds that a station still has a bike (or dock) when you get there.
 *
 * Same method as analysis/02_availability_backtest.py: bikes leave and arrive
 * at random at the station's usual rates for this hour, then the result is
 * calibrated against what the snapshots showed really happens.
 * No page code in here, so it can be run and checked on its own.
 */

const TERMS = 40;
const HORIZONS = [5, 10, 15, 20]; // minutes the model was fitted for

function poisson(lambda) {
  const pmf = new Float64Array(TERMS);
  pmf[0] = Math.exp(-lambda);
  for (let k = 1; k < TERMS; k++) pmf[k] = (pmf[k - 1] * lambda) / k;
  return pmf;
}

/** P(at least one left) when `out` are expected to go and `inn` to come back. */
export function rawChance(n, out, inn) {
  const gone = poisson(out);
  const back = poisson(inn);
  const atLeast = new Float64Array(TERMS + 1); // P(returned >= j)
  for (let j = TERMS - 1; j >= 0; j--) atLeast[j] = atLeast[j + 1] + back[j];
  let p = 0;
  for (let k = 0; k < TERMS; k++) {
    p += gone[k] * atLeast[Math.min(Math.max(k - n + 1, 0), TERMS)];
  }
  return Math.min(Math.max(p, 1e-4), 1 - 1e-4);
}

function calibrated(n, outPerHour, inPerHour, minutes, fit) {
  const t = (minutes / 60) * fit.scale;
  const p = rawChance(n, outPerHour * t, inPerHour * t);
  const [offset, slope] = n === 0 ? fit.zero : fit.some;
  return 1 / (1 + Math.exp(-(offset + slope * Math.log(p / (1 - p)))));
}

/**
 * @param fits     model.bike or model.dock from app.json
 * @param n        bikes (or open docks) there now
 * @param outRate  how many usually go per hour (departures for bikes, arrivals for docks)
 * @param inRate   how many usually come back per hour
 * @param minutes  how long until you arrive
 */
export function chance(fits, n, outRate, inRate, minutes) {
  if (minutes < 1) return n > 0 ? 1 : 0;
  const m = Math.min(Math.max(minutes, HORIZONS[0]), HORIZONS.at(-1));
  const hi = HORIZONS.find((h) => h >= m);
  const lo = HORIZONS.findLast((h) => h <= m);
  // Below 5 minutes keep the 5-minute calibration but use the real time.
  const at = (h) => calibrated(n, outRate, inRate, Math.min(minutes, h), fits[h]);
  if (lo === hi) return at(hi);
  const w = (m - lo) / (hi - lo);
  return at(lo) * (1 - w) + at(hi) * w;
}

/** Walking minutes: straight-line distance, plus 25% for the street grid, at 80 m a minute. */
export function walkMinutes(a, b) {
  const rad = Math.PI / 180;
  const x = (b.lng - a.lng) * rad * Math.cos(((a.lat + b.lat) / 2) * rad);
  const y = (b.lat - a.lat) * rad;
  return (Math.hypot(x, y) * 6371000 * 1.25) / 80;
}

/** Hour of day and weekday/weekend in New York, wherever the visitor's clock is set. */
export function newYorkTime(date = new Date()) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour: "2-digit", hourCycle: "h23", weekday: "short",
    }).formatToParts(date).map((p) => [p.type, p.value]),
  );
  return { hour: Number(parts.hour), weekend: ["Sat", "Sun"].includes(parts.weekday) };
}
