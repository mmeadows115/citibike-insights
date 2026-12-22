/**
 * Chance that a station still has enough bikes, e-bikes or docks when you get there.
 *
 * Same method as analysis/02_availability_backtest.py: bikes leave and arrive
 * at random at the station's usual rates for this hour, then the result is
 * calibrated against what the snapshots showed really happens.
 * No page code in here, so it can be run and checked on its own.
 */

const TERMS = 100; // enough for 30+ minutes at the busiest station
const HORIZONS = [5, 10, 15, 20, 25, 30]; // minutes the model was fitted for

function poisson(lambda) {
  const pmf = new Float64Array(TERMS);
  pmf[0] = Math.exp(-lambda);
  for (let k = 1; k < TERMS; k++) pmf[k] = (pmf[k - 1] * lambda) / k;
  return pmf;
}

/** P(taken - returned <= spare), where spare = there now - needed (negative if short). */
export function rawChance(spare, out, inn) {
  const taken = poisson(out);
  const returned = poisson(inn);
  const atLeast = new Float64Array(TERMS + 1); // P(returned >= j)
  for (let j = TERMS - 1; j >= 0; j--) atLeast[j] = atLeast[j + 1] + returned[j];
  let p = 0;
  for (let k = 0; k < TERMS; k++) {
    p += taken[k] * atLeast[Math.min(Math.max(k - spare, 0), TERMS)];
  }
  return Math.min(Math.max(p, 1e-4), 1 - 1e-4);
}

function calibrated(spare, outPerHour, inPerHour, minutes, fit) {
  const t = (minutes / 60) * fit.scale;
  const p = rawChance(spare, outPerHour * t, inPerHour * t);
  const [offset, slope] = spare < 0 ? fit.short : fit.enough;
  return 1 / (1 + Math.exp(-(offset + slope * Math.log(p / (1 - p)))));
}

/**
 * @param fits     model.bike, model.ebike or model.dock from app.json
 * @param now      bikes, e-bikes or open docks at the last count
 * @param needed   how many you need, 1 to 6
 * @param outRate  how many usually go per hour (departures for bikes, arrivals for docks)
 * @param inRate   how many usually come back per hour
 * @param minutes  from the last count until you arrive: the count's age plus your travel time
 */
export function chance(fits, now, needed, outRate, inRate, minutes) {
  // Each group size has its own calibration, which can differ by a point or so.
  // Needing more can never be likelier, so cap at the odds for smaller groups.
  let p = 1;
  for (let g = 1; g <= needed; g++) p = Math.min(p, forGroup(fits[g], now - g, outRate, inRate, minutes));
  return p;
}

function forGroup(fit, spare, outRate, inRate, minutes) {
  const first = HORIZONS[0], last = HORIZONS.at(-1);
  // Outside the fitted range, use the real time with the nearest calibration.
  const at = (h, m = h) => calibrated(spare, outRate, inRate, m, fit[h]);
  if (minutes <= first) return at(first, minutes);
  if (minutes >= last) return at(last, minutes);
  const hi = HORIZONS.find((h) => h >= minutes);
  const lo = hi - 5;
  const w = (minutes - lo) / 5;
  return at(lo) * (1 - w) + at(hi) * w;
}

/** Walking minutes: straight-line distance, plus 25% for the street grid, at 80 m a minute. */
export function walkMinutes(a, b) {
  const rad = Math.PI / 180;
  const x = (b.lng - a.lng) * rad * Math.cos(((a.lat + b.lat) / 2) * rad);
  const y = (b.lat - a.lat) * rad;
  return (Math.hypot(x, y) * 6371000 * 1.25) / 80;
}

/**
 * Hour of day in New York, wherever the visitor's clock is set, and whether today
 * rides like a weekend: Saturday, Sunday, or one of `holidays` ("YYYY-MM-DD").
 */
export function newYorkTime(holidays, date = new Date()) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-US", {
      timeZone: "America/New_York", hour: "2-digit", hourCycle: "h23", weekday: "short",
      year: "numeric", month: "2-digit", day: "2-digit",
    }).formatToParts(date).map((p) => [p.type, p.value]),
  );
  const today = `${parts.year}-${parts.month}-${parts.day}`;
  return {
    hour: Number(parts.hour),
    weekend: ["Sat", "Sun"].includes(parts.weekday) || holidays.includes(today),
  };
}
