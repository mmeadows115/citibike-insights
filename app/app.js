import { chance, walkMinutes, newYorkTime } from "./model.js";

const STATUS_URL = "https://gbfs.lyft.com/gbfs/2.3/bkn/en/station_status.json";
const REFRESH_MS = 60_000; // the feed itself updates about once a minute (the page text says so too)
const MAX_WALK = 20; // minutes; with the age of the count this stays inside the tested 30
const SHOWN = 6;
// Arriving to too few costs about this many minutes: finding and walking to another station.
const MISS_COST = 15;

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

const state = {
  mode: "bike",
  needed: 1,
  eta: 10,
  place: { lat: 40.7359, lng: -73.9906, label: "Union Square" },
  selected: null,
  updated: null, // epoch ms of the feed's own timestamp
};
let model, holidays, stations, averageRates, averageEbikeShare, map, pin, layer;

// The three things to look for: what to call one, the results heading, and the live count.
const MODES = {
  bike: { noun: "bike", heading: "Bikes now", count: (s) => s.live.bikes },
  ebike: { noun: "e-bike", heading: "E-bikes now", count: (s) => s.live.ebikes },
  dock: { noun: "open dock", heading: "Docks now", count: (s) => s.live.docks },
};
const mode = () => MODES[state.mode];

// ---------------------------------------------------------------- data

async function loadApp() {
  const res = await fetch("data/app.json");
  if (!res.ok) throw new Error(`app.json: HTTP ${res.status}`);
  const data = await res.json();
  model = data.model;
  holidays = data.holidays;
  describeData(data);
  stations = data.stations.map(([id, name, lat, lng, capacity, rates, ebikePct]) =>
    ({ id, name, lat, lng, capacity, rates, ebikeShare: ebikePct / 100, live: null }));

  // Stations too new to have trip history borrow the network average.
  const known = stations.filter((s) => s.rates);
  averageRates = Array.from({ length: 96 }, (_, i) =>
    known.reduce((sum, s) => sum + s.rates[i], 0) / known.length);
  averageEbikeShare = known.reduce((sum, s) => sum + s.ebikeShare, 0) / known.length;
}

async function loadLive() {
  // "no-cache" still checks every time, but skips the 1 MB download if nothing changed.
  const res = await fetch(STATUS_URL, { cache: "no-cache" });
  if (!res.ok) throw new Error(`station_status: HTTP ${res.status}`);
  const feed = await res.json();
  const byId = new Map(feed.data.stations.map((s) => [s.station_id, s]));
  for (const s of stations) {
    const f = byId.get(s.id);
    s.live = f && f.is_installed
      ? { bikes: f.num_bikes_available, ebikes: f.num_ebikes_available ?? 0,
          docks: f.num_docks_available, renting: !!f.is_renting, returning: !!f.is_returning }
      : null;
  }
  state.updated = feed.last_updated * 1000;
}

/** Usual departures and arrivals per hour, of e-bikes only when `ebikes` is true. */
function rates(s, { hour, weekend }, ebikes = false) {
  const r = s.rates ?? averageRates;
  const base = weekend ? 48 : 0;
  const share = !ebikes ? 1 : s.rates ? s.ebikeShare : averageEbikeShare;
  return { leave: (r[base + hour] / 10) * share, arrive: (r[base + 24 + hour] / 10) * share };
}

/** Seconds since Citi Bike took the count on screen. Capped in case the visitor's clock is off. */
const countAge = () => Math.min(Math.max((Date.now() - state.updated) / 1000, 0), 3600);

function score(s, now) {
  const usable = s.live && (state.mode === "dock" ? s.live.returning : s.live.renting);
  if (!usable) return null;
  const walk = walkMinutes(state.place, s);
  const { leave, arrive } = rates(s, now);
  // Bikes keep moving after the count was taken, so its age is part of the wait.
  const age = countAge() / 60;
  let p;
  if (state.mode === "dock") {
    p = chance(model.dock, s.live.docks, state.needed, arrive, leave, age + state.eta);
  } else {
    p = chance(model.bike, s.live.bikes, state.needed, leave, arrive, age + walk);
    if (state.mode === "ebike") {
      const e = rates(s, now, true);
      // Every e-bike is a bike, so the e-bike odds can't be the better of the two.
      p = Math.min(p, chance(model.ebike, s.live.ebikes, state.needed, e.leave, e.arrive, age + walk));
    }
  }
  return { s, walk, p, cost: walk + (1 - p) * MISS_COST };
}

const tier = (p) => (p >= 0.9 ? "good" : p >= 0.5 ? "risky" : "unlikely");
const percent = (p) => {
  // Floor, so the number never claims a better tier than its map color.
  const v = Math.floor(p * 100);
  return v >= 99 ? "99%+" : v < 1 ? "<1%" : `${v}%`;
};

// ---------------------------------------------------------------- results

function render() {
  if (!stations || !state.updated) return;
  const now = newYorkTime(holidays);
  const scored = stations.map((s) => score(s, now)).filter(Boolean);
  const nearby = scored.filter((o) => o.walk <= MAX_WALK).sort((a, b) => a.cost - b.cost);
  const top = nearby.slice(0, SHOWN);

  if (!state.selected || !state.pinned) state.selected = top[0]?.s ?? null;

  // Rebuilding the list would drop keyboard focus, so put it back afterwards.
  const focused = document.activeElement?.dataset?.station;
  $("list").replaceChildren(...top.map(resultRow));
  if (focused) $("list").querySelector(`[data-station="${CSS.escape(focused)}"]`)?.focus();

  showStatus(top.length);
  drawStations(scored);
  drawDetail(now);
}

function resultRow({ s, walk, p }) {
  const { bikes, ebikes } = s.live;
  const btn = el("button", { type: "button", textContent: s.name });
  btn.dataset.station = s.id;
  btn.setAttribute("aria-pressed", String(s === state.selected));
  const count = el("td", {}, String(mode().count(s)));
  if (state.mode === "bike" && bikes) count.append(el("small", { textContent: `${ebikes} electric` }));
  if (state.mode === "ebike" && bikes) count.append(el("small", { textContent: `of ${plural(bikes, "bike")}` }));
  const row = el("tr", { className: s === state.selected ? "selected" : "" },
    el("td", {}, btn),
    el("td", { textContent: `${Math.max(1, Math.round(walk))} min` }),
    count,
    el("td", { textContent: percent(p) }));
  row.addEventListener("click", () => select(s, true));
  return row;
}

function showStatus(found) {
  const text = found
    ? `Best options for ${plural(state.needed, mode().noun)} near ${state.place.label}:`
    : `No stations within a ${MAX_WALK}-minute walk of ${state.place.label}. Try another spot.`;
  if ($("status").textContent !== text) $("status").textContent = text; // don't re-announce
  $("results").hidden = !found;
  $("col-now").textContent = mode().heading;
  showAge();
}

function showAge() {
  if (!state.updated) return;
  const s = Math.round(countAge());
  const ago = s < 60 ? `${s} seconds` : `${Math.floor(s / 60)} min ${s % 60} s`;
  const time = new Date(state.updated).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  $("age").textContent = `This count is from ${time}, ${ago} ago.` +
    (state.failed ? " The last refresh failed; trying again within a minute." : "");
  $("u-count").textContent = `Count from ${time}`;
}

function select(s, fromList) {
  state.selected = s;
  state.pinned = true;
  render();
  if (fromList) map.panTo([s.lat, s.lng]);
}

// ---------------------------------------------------------------- map

const MARK = {
  good: { fillColor: "#1f4e8c", color: "#1f4e8c", fillOpacity: 1 },
  risky: { fillColor: "#9cc3ea", color: "#1f4e8c", fillOpacity: 1 },
  unlikely: { fillColor: "#ffffff", color: "#1f4e8c", fillOpacity: 1 },
};

function startMap() {
  map = L.map("map", { preferCanvas: true }).setView([state.place.lat, state.place.lng], 15);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  map.attributionControl.setPrefix('<a href="https://leafletjs.com">Leaflet</a>');
  layer = L.layerGroup().addTo(map);
  // An X for "you are here", drawn above the station dots.
  pin = L.marker([state.place.lat, state.place.lng], {
    icon: L.divIcon({
      className: "",
      html: '<svg width="20" height="20" viewBox="0 0 20 20"><path d="M3 3 17 17M17 3 3 17" stroke="#fff" stroke-width="7"/><path d="M3 3 17 17M17 3 3 17" stroke="#c00" stroke-width="3.5"/></svg>',
      iconSize: [20, 20], iconAnchor: [10, 10],
    }),
    interactive: false, keyboard: false,
  }).addTo(map);
  map.on("click", (e) => setPlace(e.latlng.lat, e.latlng.lng, "the point you picked"));
  map.on("zoomend", render);
  new ResizeObserver(() => map.invalidateSize()).observe($("map"));
}

function drawStations(scored) {
  layer.clearLayers();
  const z = map.getZoom();
  const radius = z >= 16 ? 9 : z >= 15 ? 7 : z >= 14 ? 5 : 3;
  for (const { s, p } of scored) {
    const picked = s === state.selected;
    const n = plural(mode().count(s), mode().noun);
    L.circleMarker([s.lat, s.lng], {
      ...MARK[tier(p)], radius: picked ? radius + 4 : radius, weight: picked ? 5 : z >= 14 ? 2 : 1,
      bubblingMouseEvents: false,
    })
      .bindTooltip(() => el("span", { textContent: `${s.name}: ${n} now, ${percent(p)} chance of ${state.needed}` }))
      .on("click", () => select(s, false))
      .addTo(layer);
  }
}

// ---------------------------------------------------------------- station detail

const HOUR = (h) => `${h % 12 || 12} ${h < 12 ? "am" : "pm"}`;

function drawDetail(now) {
  const s = state.selected;
  $("detail").hidden = !s;
  if (!s) return;
  const day = now.weekend ? "weekend day or holiday" : "weekday";
  const ebikes = state.mode === "ebike";
  const leave = [], arrive = [];
  for (let h = 0; h < 24; h++) {
    const r = rates(s, { hour: h, weekend: now.weekend }, ebikes);
    leave.push(r.leave);
    arrive.push(r.arrive);
  }
  $("d-name").textContent = s.name;
  $("d-caption").textContent = `${ebikes ? "E-bikes" : "Bikes"} per hour, average ${day}` +
    (s.rates ? "" : " (new station: citywide average)");
  drawChart(leave, arrive, now.hour);

  const rows = leave.map((v, h) => el("tr", {},
    el("th", { scope: "row", textContent: HOUR(h) }),
    el("td", { textContent: v.toFixed(1) }), el("td", { textContent: arrive[h].toFixed(1) })));
  $("d-table").replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, ...["Hour", "Leaving", "Arriving"].map((t) =>
      el("th", { scope: "col", textContent: t })))),
    el("tbody", {}, ...rows)));
}

function drawChart(leave, arrive, hourNow) {
  const W = 400, H = 180, left = 30, right = 8, top = 10, bottom = 24;
  const peak = Math.max(...leave, ...arrive, 1);
  const step = [1, 2, 5, 10, 20, 50].find((v) => peak / v <= 4) ?? 100;
  const yMax = Math.ceil(peak / step) * step;
  const x = (h) => left + (h / 23) * (W - left - right);
  const y = (v) => H - bottom - (v / yMax) * (H - top - bottom);
  const path = (d) => d.map((v, h) => `${h ? "L" : "M"}${x(h).toFixed(1)} ${y(v).toFixed(1)}`).join("");

  let g = "";
  for (let v = 0; v <= yMax; v += step) {
    g += `<line class="grid" x1="${left}" x2="${W - right}" y1="${y(v)}" y2="${y(v)}"/>` +
         `<text x="${left - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;
  }
  for (const h of [0, 6, 12, 18]) g += `<text x="${x(h)}" y="${H - 6}" text-anchor="middle">${HOUR(h)}</text>`;
  g += `<line class="now" x1="${x(hourNow)}" x2="${x(hourNow)}" y1="${top}" y2="${H - bottom}"/>`;
  g += `<path class="leave" d="${path(leave)}"/><path class="arrive" d="${path(arrive)}"/>`;
  g += `<g class="hover" visibility="hidden"><line class="cross" y1="${top}" y2="${H - bottom}"/>` +
       `<circle class="c-leave" r="4"/><circle class="c-arrive" r="4"/></g>`;

  const box = $("chart");
  // Only numbers and fixed labels go into this markup, never station names.
  const sample = (cls) => `<svg viewBox="0 0 30 8" aria-hidden="true"><line class="sample ${cls}" x2="30" y1="4" y2="4"/></svg>`;
  box.innerHTML =
    `<svg class="plot" viewBox="0 0 ${W} ${H}" role="img" aria-label="Bikes leaving and arriving by hour. The table below has the numbers.">${g}</svg>` +
    `<small class="key"><span>${sample("leave")}leaving</span><span>${sample("arrive")}arriving</span></small>` +
    `<small class="readout" style="display:block"></small>`;
  const svg = box.querySelector(".plot"), hover = box.querySelector(".hover");
  const readout = box.querySelector(".readout");
  const read = (h, note = "") => {
    readout.textContent = `${HOUR(h)}${note}: ${leave[h].toFixed(1)} leaving, ${arrive[h].toFixed(1)} arriving`;
  };
  read(hourNow, " (now)");
  svg.addEventListener("pointermove", (e) => {
    const r = svg.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    const h = Math.min(23, Math.max(0, Math.round(((px - left) / (W - left - right)) * 23)));
    hover.setAttribute("visibility", "visible");
    const line = hover.querySelector("line");
    line.setAttribute("x1", x(h)); line.setAttribute("x2", x(h));
    hover.querySelector(".c-leave").setAttribute("transform", `translate(${x(h)} ${y(leave[h])})`);
    hover.querySelector(".c-arrive").setAttribute("transform", `translate(${x(h)} ${y(arrive[h])})`);
    read(h);
  });
  svg.addEventListener("pointerleave", () => { hover.setAttribute("visibility", "hidden"); read(hourNow, " (now)"); });
}

// ---------------------------------------------------------------- controls

function setPlace(lat, lng, label, { move = false } = {}) {
  state.place = { lat, lng, label };
  state.pinned = false;
  pin.setLatLng([lat, lng]);
  if (move) map.setView([lat, lng], Math.max(map.getZoom(), 15));
  if (label === "the point you picked" || label === "you") $("place").value = "";
  $("place-hint").textContent = "Or click the map.";
  render();
}

function wireControls() {
  $("form").addEventListener("submit", (e) => e.preventDefault());
  const readForm = () => {
    state.mode = document.querySelector('input[name="mode"]:checked').value;
    state.needed = Number($("needed").value);
    state.eta = Number($("eta").value);
    $("eta-row").hidden = state.mode !== "dock";
    for (const [key, { noun }] of Object.entries(MODES)) {
      $(`word-${key}`).textContent = state.needed === 1 ? noun : `${noun}s`;
    }
  };
  for (const input of [$("needed"), $("eta"), ...document.querySelectorAll('input[name="mode"]')]) {
    input.addEventListener("change", () => { readForm(); state.pinned = false; render(); });
  }
  readForm(); // browsers may restore earlier choices on reload

  $("places").append(...stations.map((s) => el("option", { value: s.name })));
  $("place").addEventListener("change", () => {
    const q = $("place").value.trim().toLowerCase();
    if (!q) return;
    // Many streets cross several boroughs, so prefer the match nearest to where we are.
    const s = stations.find((o) => o.name.toLowerCase() === q)
      ?? stations.filter((o) => o.name.toLowerCase().includes(q))
        .sort((a, b) => walkMinutes(state.place, a) - walkMinutes(state.place, b))[0];
    if (s) {
      $("place").value = s.name;
      setPlace(s.lat, s.lng, s.name, { move: true });
    } else {
      $("place-hint").textContent = `No station matches "${$("place").value}". Try a cross street, or click the map.`;
    }
  });

  $("locate").addEventListener("click", () => {
    if (!navigator.geolocation) {
      $("place-hint").textContent = "This browser can't share a location. Click the map instead.";
      return;
    }
    $("place-hint").textContent = "Finding you…";
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => setPlace(coords.latitude, coords.longitude, "you", { move: true }),
      () => { $("place-hint").textContent = "Couldn't get your location. Click the map or search for a station."; },
      { enableHighAccuracy: true, timeout: 10_000, maximumAge: 60_000 },
    );
  });
}

// ---------------------------------------------------------------- start

async function refresh() {
  try {
    await loadLive();
    state.failed = false;
  } catch (err) {
    console.error(err);
    state.failed = true;
  }
  // Draw even after a failure: the count on screen is older now, and the odds should say so.
  if (state.updated) render();
  else $("status").textContent = "Couldn't reach Citi Bike's live feed. Trying again within a minute.";
}

/** Accuracy and dates come from the data file, so they change with every refit. */
function describeData({ trips_period: [from, to], model: m }) {
  const day = (iso, options, shift = 0) => new Date(Date.parse(`${iso}T12:00Z`) + shift * 86_400_000)
    .toLocaleDateString("en-US", { ...options, timeZone: "UTC" });
  const full = { month: "short", day: "numeric", year: "numeric" }, month = { month: "short", year: "numeric" };
  $("a-when").textContent = `${m.check.minutes} minutes ahead, on unseen days: ` +
    `${day(m.trained_before, full)} to ${day(m.tested_to, full)}.`;
  $("u-fit").textContent = `Snapshots, ${day(m.trained_from, full)} to ${day(m.trained_before, full, -1)}`;
  $("u-trips").textContent = `Trips, ${day(from, month)} to ${day(to, month)}`;

  const kinds = [["bike", "Bikes"], ["ebike", "E-bikes"], ["dock", "Docks"]];
  const pct = (v) => `${Math.round(v * 100)}%`;
  $("a-charts").innerHTML = kinds.map(([key, name]) => accuracyChart(name, m.check[key].filter(Boolean), pct)).join("");
  $("a-gain").replaceChildren(...kinds.map(([key, name]) => el("tr", {},
    el("td", { textContent: name }),
    el("td", { textContent: m.gain[key].map((v) => Math.round(v * 100)).join("–") + "% lower" }))));
  $("a-table").replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, ...["Forecast", ...kinds.map(([, name]) => name)].map((t) =>
      el("th", { scope: "col", textContent: t })))),
    el("tbody", {}, ...Array.from({ length: 10 }, (_, i) => el("tr", {},
      el("th", { scope: "row", textContent: `${i * 10}–${i * 10 + 10}%` }),
      ...kinds.map(([key]) => el("td", { textContent: m.check[key][i] ? pct(m.check[key][i][1]) : "–" })))))));
}

function accuracyChart(name, points, pct) {
  const S = 180, left = 34, right = 8, top = 24, bottom = 22;
  const x = (v) => (left + v * (S - left - right)).toFixed(1);
  const y = (v) => (S - bottom - v * (S - top - bottom)).toFixed(1);
  let g = `<text x="${left}" y="12" font-weight="600">${name}</text>`;
  for (const v of [0, 0.5, 1]) {
    g += `<text x="${left - 5}" y="${+y(v) + 4}" text-anchor="end">${pct(v)}</text>` +
         `<text x="${x(v)}" y="${S - 6}" text-anchor="${v === 1 ? "end" : "middle"}">${pct(v)}</text>`;
  }
  g += `<line class="axis" x1="${x(0)}" y1="${y(0)}" x2="${x(1)}" y2="${y(0)}"/>` +
       `<line class="axis" x1="${x(0)}" y1="${y(0)}" x2="${x(0)}" y2="${y(1)}"/>` +
       `<line class="perfect" x1="${x(0)}" y1="${y(0)}" x2="${x(1)}" y2="${y(1)}"/>`;
  for (const [said, was] of points) {
    g += `<circle cx="${x(said)}" cy="${y(was)}" r="4" fill="currentColor"/>` +
         `<circle class="hit" cx="${x(said)}" cy="${y(was)}" r="9"><title>Forecast ${pct(said)}, came true ${pct(was)}</title></circle>`;
  }
  return `<svg viewBox="0 0 ${S} ${S}" role="img" aria-label="${name}: forecast against what happened. The table below has the numbers.">${g}</svg>`;
}

try {
  await loadApp();
  startMap();
  wireControls();
  await refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
  setInterval(showAge, 5000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && Date.now() - state.updated > REFRESH_MS) refresh();
  });
} catch (err) {
  console.error(err);
  $("status").textContent = "The app couldn't load its station data. Try reloading the page.";
}
