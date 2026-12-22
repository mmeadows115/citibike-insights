import { chance, walkMinutes, newYorkTime } from "./model.js";

const STATUS_URL = "https://gbfs.lyft.com/gbfs/2.3/bkn/en/station_status.json";
const REFRESH_MS = 60_000; // the feed itself updates about once a minute
const MAX_WALK = 20; // minutes; also the furthest ahead the forecast was tested
const SHOWN = 6;
// Arriving to nothing costs about this many minutes: finding and walking to another station.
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
  eta: 10,
  place: { lat: 40.7359, lng: -73.9906, label: "Union Square" },
  selected: null,
  updated: null, // epoch ms of the feed's own timestamp
};
let model, stations, averageRates, map, pin, layer;

// ---------------------------------------------------------------- data

async function loadApp() {
  const res = await fetch("data/app.json");
  if (!res.ok) throw new Error(`app.json: HTTP ${res.status}`);
  const data = await res.json();
  model = data.model;
  stations = data.stations.map(([id, name, lat, lng, capacity, rates]) =>
    ({ id, name, lat, lng, capacity, rates, live: null }));

  // Stations too new to have trip history borrow the network average.
  const known = stations.filter((s) => s.rates);
  averageRates = Array.from({ length: 96 }, (_, i) =>
    known.reduce((sum, s) => sum + s.rates[i], 0) / known.length);
}

async function loadLive() {
  const res = await fetch(STATUS_URL, { cache: "no-store" });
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

/** Usual departures and arrivals per hour; hour and day type default to now in New York. */
function rates(s, { hour, weekend } = newYorkTime()) {
  const r = s.rates ?? averageRates;
  const base = weekend ? 48 : 0;
  return { leave: r[base + hour] / 10, arrive: r[base + 24 + hour] / 10 };
}

function score(s, now) {
  const usable = s.live && (state.mode === "bike" ? s.live.renting : s.live.returning);
  if (!usable) return null;
  const walk = walkMinutes(state.place, s);
  const { leave, arrive } = rates(s, now);
  const p = state.mode === "bike"
    ? chance(model.bike, s.live.bikes, leave, arrive, walk)
    : chance(model.dock, s.live.docks, arrive, leave, state.eta);
  return { s, walk, p, cost: walk + (1 - p) * MISS_COST };
}

const tier = (p) => (p >= 0.9 ? "good" : p >= 0.5 ? "risky" : "unlikely");
const TIER_TEXT = { good: "good bet", risky: "risky", unlikely: "unlikely" };
const percent = (p) => {
  // Floor, so the number never claims a better tier than its label.
  const v = Math.floor(p * 100);
  return v >= 99 ? "99%+" : v < 1 ? "<1%" : `${v}%`;
};

// ---------------------------------------------------------------- results

function render() {
  if (!stations || !state.updated) return;
  const now = newYorkTime();
  const scored = stations.map((s) => score(s, now)).filter(Boolean);
  const nearby = scored.filter((o) => o.walk <= MAX_WALK).sort((a, b) => a.cost - b.cost);
  const top = nearby.slice(0, SHOWN);

  if (!state.selected || !state.pinned) state.selected = top[0]?.s ?? null;

  // Rebuilding the list would drop keyboard focus, so put it back afterwards.
  const focused = document.activeElement?.dataset?.station;
  $("list").replaceChildren(...top.map((o) => el("li", {}, optionButton(o))));
  if (focused) $("list").querySelector(`[data-station="${CSS.escape(focused)}"]`)?.focus();

  showStatus(top.length);
  drawStations(scored);
  drawDetail(now);
}

function optionButton({ s, walk, p }) {
  const t = tier(p);
  const { bikes, ebikes, docks } = s.live;
  const count = state.mode === "bike"
    ? `${plural(bikes, "bike")}${bikes ? `, ${ebikes} electric` : ""}`
    : `${plural(docks, "open dock")}`;
  const btn = el("button", { type: "button", className: "option" },
    el("span", { className: "name", textContent: s.name }),
    el("span", { className: "meta", textContent: `${Math.max(1, Math.round(walk))} min walk: ${count}` }),
    el("span", { className: "odds" },
      el("span", { className: "pct", textContent: percent(p) }),
      el("span", { className: "tag" }, el("i", { className: `k ${t}` }), TIER_TEXT[t])));
  btn.dataset.station = s.id;
  btn.setAttribute("aria-pressed", String(s === state.selected));
  btn.addEventListener("click", () => select(s, true));
  return btn;
}

function showStatus(found) {
  const age = Math.max(0, Math.round((Date.now() - state.updated) / 1000));
  const when = age < 90 ? "just now" : `${Math.round(age / 60)} min ago`;
  const what = state.mode === "bike" ? "a bike near" : "a dock near";
  $("status").className = "status";
  $("status").textContent = found
    ? `For ${what} ${state.place.label}. Counts updated ${when}.`
    : `No stations within a ${MAX_WALK}-minute walk of ${state.place.label}. Try another spot.`;
}

function select(s, fromList) {
  state.selected = s;
  state.pinned = true;
  render();
  if (fromList) map.panTo([s.lat, s.lng]);
}

// ---------------------------------------------------------------- map

const MARK = {
  good: { fillColor: "#5b54e8", color: "#1d1b3a", fillOpacity: 1 },
  risky: { fillColor: "#ffcf3f", color: "#1d1b3a", fillOpacity: 1 },
  unlikely: { fillColor: "#ffffff", color: "#d9482b", fillOpacity: 1 },
};

function startMap() {
  map = L.map("map", { preferCanvas: true }).setView([state.place.lat, state.place.lng], 15);
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  layer = L.layerGroup().addTo(map);
  pin = L.marker([state.place.lat, state.place.lng], {
    icon: L.divIcon({ className: "", html: '<div class="pin"></div>', iconSize: [18, 18], iconAnchor: [9, 20] }),
    interactive: false, keyboard: false,
  }).addTo(map);
  map.on("click", (e) => setPlace(e.latlng.lat, e.latlng.lng, "your pin"));
  map.on("zoomend", render);
  new ResizeObserver(() => map.invalidateSize()).observe($("map"));
}

function drawStations(scored) {
  layer.clearLayers();
  const z = map.getZoom();
  const radius = z >= 16 ? 9 : z >= 15 ? 7 : z >= 14 ? 5 : 3;
  for (const { s, p } of scored) {
    const picked = s === state.selected;
    const n = state.mode === "bike" ? plural(s.live.bikes, "bike") : plural(s.live.docks, "open dock");
    L.circleMarker([s.lat, s.lng], {
      ...MARK[tier(p)], radius: picked ? radius + 4 : radius, weight: picked ? 4 : z >= 14 ? 2 : 1,
      bubblingMouseEvents: false,
    })
      .bindTooltip(() => el("span", { textContent: `${s.name}: ${n} now, ${percent(p)}` }))
      .on("click", () => select(s, false))
      .addTo(layer);
  }
}

// ---------------------------------------------------------------- station detail

const perHour = (v, one, many) => {
  const n = Math.round(v);
  return n ? `about ${plural(n, "bike")} ${n === 1 ? one : many}` : `hardly any bikes ${many}`;
};
const HOUR = (h) => `${h % 12 || 12} ${h < 12 ? "am" : "pm"}`;

function drawDetail(now) {
  const s = state.selected;
  $("detail").hidden = !s;
  if (!s) return;
  const day = now.weekend ? "weekend" : "weekday";
  const leave = [], arrive = [];
  for (let h = 0; h < 24; h++) {
    const r = rates(s, { hour: h, weekend: now.weekend });
    leave.push(r.leave);
    arrive.push(r.arrive);
  }
  $("d-name").textContent = s.name;
  $("d-summary").textContent = s.rates
    ? `Around ${HOUR(now.hour)} on a typical ${day}, ${perHour(leave[now.hour], "leaves", "leave")} ` +
      `and ${perHour(arrive[now.hour], "arrives", "arrive")} per hour.`
    : "This station is too new to have trip history, so its forecast uses the citywide average.";
  $("d-caption").textContent = `Bikes per hour, average ${day}`;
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
       `<circle class="leave" r="4.5"/><circle class="arrive" r="4.5"/></g>`;

  const box = $("chart");
  // Only numbers and fixed labels go into this markup, never station names.
  box.innerHTML =
    `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Bikes leaving and arriving by hour. The table below has the numbers.">${g}</svg>` +
    `<div class="key"><span><i class="leave"></i>leaving</span><span><i class="arrive"></i>arriving</span></div>`;
  const svg = box.querySelector("svg"), hover = box.querySelector(".hover");
  const tip = el("div", { className: "tip", hidden: true });
  box.append(tip);
  svg.addEventListener("pointermove", (e) => {
    const r = svg.getBoundingClientRect();
    const px = ((e.clientX - r.left) / r.width) * W;
    const h = Math.min(23, Math.max(0, Math.round(((px - left) / (W - left - right)) * 23)));
    hover.setAttribute("visibility", "visible");
    const line = hover.querySelector("line");
    line.setAttribute("x1", x(h)); line.setAttribute("x2", x(h));
    hover.querySelector("circle.leave").setAttribute("transform", `translate(${x(h)} ${y(leave[h])})`);
    hover.querySelector("circle.arrive").setAttribute("transform", `translate(${x(h)} ${y(arrive[h])})`);
    tip.hidden = false;
    tip.textContent = `${HOUR(h)}: ${leave[h].toFixed(1)} leaving, ${arrive[h].toFixed(1)} arriving`;
    const at = (x(h) / W) * r.width;
    tip.style.left = `${Math.min(Math.max(at - tip.offsetWidth / 2, 0), r.width - tip.offsetWidth)}px`;
  });
  svg.addEventListener("pointerleave", () => { hover.setAttribute("visibility", "hidden"); tip.hidden = true; });
}

// ---------------------------------------------------------------- controls

function setPlace(lat, lng, label, { move = false } = {}) {
  state.place = { lat, lng, label };
  state.pinned = false;
  pin.setLatLng([lat, lng]);
  if (move) map.setView([lat, lng], Math.max(map.getZoom(), 15));
  if (label === "your pin" || label === "you") $("place").value = "";
  $("place-hint").textContent = "Or tap the map to drop a pin.";
  render();
}

function wireControls() {
  document.querySelectorAll('input[name="mode"]').forEach((r) => r.addEventListener("change", () => {
    state.mode = r.value;
    state.pinned = false;
    $("eta").hidden = r.value !== "dock";
    $("place-label").textContent = r.value === "bike" ? "Starting near" : "Ending near";
    render();
  }));
  document.querySelectorAll('input[name="eta"]').forEach((r) => r.addEventListener("change", () => {
    state.eta = Number(r.value);
    render();
  }));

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
      $("place-hint").textContent = `No station matches "${$("place").value}". Try a cross street, or tap the map.`;
    }
  });

  $("locate").addEventListener("click", () => {
    if (!navigator.geolocation) {
      $("place-hint").textContent = "This browser can't share a location. Tap the map instead.";
      return;
    }
    $("place-hint").textContent = "Finding you…";
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => setPlace(coords.latitude, coords.longitude, "you", { move: true }),
      () => { $("place-hint").textContent = "Couldn't get your location. Tap the map or search for a station."; },
      { enableHighAccuracy: true, timeout: 10_000, maximumAge: 60_000 },
    );
  });
}

// ---------------------------------------------------------------- start

async function refresh() {
  try {
    await loadLive();
    render();
  } catch (err) {
    console.error(err);
    $("status").className = "status error";
    $("status").textContent = state.updated
      ? "Couldn't refresh the live counts. These are the last ones received; retrying in a minute."
      : "Couldn't reach Citi Bike's live feed. Retrying in a minute.";
  }
}

try {
  await loadApp();
  startMap();
  wireControls();
  await refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && Date.now() - state.updated > REFRESH_MS) refresh();
  });
} catch (err) {
  console.error(err);
  $("status").className = "status error";
  $("status").textContent = "The app couldn't load its station data. Try reloading the page.";
}
