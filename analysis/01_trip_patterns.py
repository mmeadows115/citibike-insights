# %% [markdown]
# # 01 · Trip patterns
#
# First pass over a year of Citi Bike trips: when people ride, how weather
# changes that, and which stations drain or fill at rush hour.
#
# Run it cell by cell in VS Code (each `# %%` is a cell), or all at once:
#     .venv/bin/python analysis/01_trip_patterns.py
#
# Needs: pipeline/trips.py, pipeline/weather.py, pipeline/station_profiles.py

# %%
import json
from pathlib import Path

import duckdb
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm

ROOT = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path.cwd()
FIG_DIR = ROOT / "analysis" / "figures"
FIG_DIR.mkdir(parents=True, exist_ok=True)

con = duckdb.connect()
TRIPS = f"{ROOT}/data/trips/*/trips.parquet"
# Keep rides that start inside the loaded months (monthly files carry a few
# rides from the previous month's last evening) and are 1 min – 3 h long.
lo, hi = con.execute(f"""
    SELECT strptime(min(month)::VARCHAR, '%Y%m'),
           strptime(max(month)::VARCHAR, '%Y%m') + INTERVAL 1 MONTH
    FROM read_parquet('{TRIPS}', hive_partitioning = true)
""").fetchone()
con.execute(f"""
    CREATE OR REPLACE VIEW trips AS
    SELECT * FROM read_parquet('{TRIPS}', hive_partitioning = true)
    WHERE duration_s BETWEEN 60 AND 3 * 3600
      AND started_at >= '{lo}' AND started_at < '{hi}'
""")
con.execute(f"CREATE OR REPLACE VIEW weather AS SELECT * FROM '{ROOT}/data/weather/hourly.parquet'")

# Chart styling: thin marks, recessive axes, text in neutral inks.
BLUE, ORANGE = "#257de0", "#f47230"
INK, INK_2, GRID = "#191919", "#666666", "#e5e5e5"
plt.rcParams.update({
    "figure.dpi": 110, "savefig.dpi": 160, "savefig.bbox": "tight",
    "font.size": 10, "text.color": INK, "axes.labelcolor": INK_2,
    "axes.edgecolor": GRID, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.8,
    "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False,
    "xtick.color": INK_2, "ytick.color": INK_2, "xtick.major.size": 0, "ytick.major.size": 0,
    "axes.titlelocation": "left", "axes.titlesize": 12, "axes.titleweight": "bold",
    "lines.linewidth": 1.6, "legend.frameon": False,
})


def save(fig, name):
    fig.savefig(FIG_DIR / name)
    print(f"  saved analysis/figures/{name}")


# %% [markdown]
# ## Overview

# %%
overview = con.execute("""
    SELECT count(*) AS trips,
           min(started_at)::DATE AS first_day,
           max(started_at)::DATE AS last_day,
           avg((member_casual = 'member')::INT) AS member_share,
           avg((rideable_type = 'electric_bike')::INT) AS ebike_share,
           median(duration_s) / 60 AS median_minutes
    FROM trips
""").df().iloc[0]
print(f"{overview.trips:,} trips, {overview.first_day:%Y-%m-%d} – {overview.last_day:%Y-%m-%d}")
print(f"members {overview.member_share:.0%}, e-bikes {overview.ebike_share:.0%}, "
      f"median trip {overview.median_minutes:.1f} min")

# %% [markdown]
# ## Seasonality: rides per day across the year

# %%
daily = con.execute("""
    SELECT started_at::DATE AS day, count(*) AS rides
    FROM trips GROUP BY 1 ORDER BY 1
""").df()
daily["avg7"] = daily.rides.rolling(7, center=True).mean()
busiest, quietest = daily.loc[daily.rides.idxmax()], daily.loc[daily.rides.idxmin()]
print(f"busiest day {busiest.day:%a %b %d %Y}: {busiest.rides:,}; "
      f"quietest {quietest.day:%a %b %d %Y}: {quietest.rides:,}")

fig, ax = plt.subplots(figsize=(10, 3.6))
ax.plot(daily.day, daily.rides, color=BLUE, alpha=0.25, linewidth=1)
ax.plot(daily.day, daily.avg7, color=BLUE)
for row, label, dx, ha in ((busiest, "busiest", -8, "right"), (quietest, "quietest", 8, "left")):
    ax.annotate(f"{label}: {row.day:%b %d}, {row.rides:,}", (row.day, row.rides), fontsize=9,
                color=INK_2, xytext=(dx, 6), textcoords="offset points", ha=ha, va="bottom")
ax.set_title("Rides per day: daily totals and 7-day average")
ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
ax.yaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}k")
ax.set_ylim(0, daily.rides.max() * 1.12)
save(fig, "01_daily_rides.png")

# %% [markdown]
# ## Time of day: weekday commute peaks vs weekend afternoons

# %%
hourly = con.execute("""
    WITH typed AS (
        SELECT started_at::DATE AS d, hour(started_at) AS h,
               CASE WHEN dayofweek(started_at) IN (0, 6) THEN 'weekend' ELSE 'weekday' END AS day_type
        FROM trips
    ), days AS (
        SELECT day_type, count(DISTINCT d) AS n_days FROM typed GROUP BY 1
    )
    SELECT day_type, h, count(*) / any_value(n_days) AS rides_per_day
    FROM typed JOIN days USING (day_type)
    GROUP BY ALL ORDER BY day_type, h
""").df()
pivot = hourly.pivot(index="h", columns="day_type", values="rides_per_day")
# The hours must add back up to every ride; this catches double counting.
n_days = con.execute("""SELECT count(DISTINCT started_at::DATE) FILTER (dayofweek(started_at) NOT IN (0, 6)),
                               count(DISTINCT started_at::DATE) FILTER (dayofweek(started_at) IN (0, 6)) FROM trips""").fetchone()
assert abs(pivot.weekday.sum() * n_days[0] + pivot.weekend.sum() * n_days[1] - overview.trips) < 1
for t in pivot:
    peak = pivot[t].idxmax()
    print(f"{t}: peak {peak:02d}:00 with {pivot[t].max():,.0f} rides/hour")

fig, ax = plt.subplots(figsize=(10, 3.6))
for t, color in (("weekday", BLUE), ("weekend", ORANGE)):
    ax.plot(pivot.index, pivot[t], color=color, label=t.capitalize())
ax.set_title("Rides started per hour, average day")
ax.set_xticks(range(0, 24, 3), [f"{h:02d}:00" for h in range(0, 24, 3)])
ax.yaxis.set_major_formatter(lambda v, _: f"{v / 1000:.0f}k")
ax.legend(loc="upper left")
save(fig, "02_hourly_profile.png")

# %% [markdown]
# ## Weather: how much does rain and cold suppress riding?
#
# Each hour is compared with the median *dry* hour of the same month, day type,
# and hour of day, so the commute peak and seasonality don't masquerade as weather.

# %%
con.execute("""
    CREATE OR REPLACE TEMP TABLE hours AS
    WITH rides AS (
        SELECT date_trunc('hour', started_at) AS hour, count(*) AS rides,
               avg((rideable_type = 'electric_bike')::INT) AS ebike_share,
               avg((member_casual = 'member')::INT) AS member_share
        FROM trips GROUP BY 1
    )
    SELECT w.hour, coalesce(r.rides, 0) AS rides, r.ebike_share, r.member_share,
           w.precipitation, w.snowfall, w.apparent_temperature,
           month(w.hour) AS m, hour(w.hour) AS h,
           CASE WHEN dayofweek(w.hour) IN (0, 6) THEN 'weekend' ELSE 'weekday' END AS day_type
    FROM weather w LEFT JOIN rides r USING (hour)
    WHERE w.hour BETWEEN (SELECT min(started_at) FROM trips) AND (SELECT max(started_at) FROM trips)
""")
con.execute("""
    CREATE OR REPLACE TEMP TABLE hours_rel AS
    WITH baseline AS (
        SELECT m, h, day_type, median(rides) AS typical
        FROM hours WHERE precipitation = 0 GROUP BY ALL
    )
    SELECT hours.*, rides / nullif(typical, 0) AS rel
    FROM hours JOIN baseline USING (m, h, day_type)
    WHERE h BETWEEN 6 AND 22   -- overnight hours are too sparse to compare
""")
rain = con.execute("""
    SELECT CASE WHEN precipitation = 0 THEN '0 (dry)'
                WHEN precipitation < 0.5 THEN '<0.5'
                WHEN precipitation < 2 THEN '0.5–2'
                WHEN precipitation < 5 THEN '2–5'
                ELSE '5+' END AS bucket,
           min(precipitation) AS sort_key,
           count(*) AS hours, median(rel) AS rel,
           avg(ebike_share) AS ebike_share, avg(member_share) AS member_share
    FROM hours_rel WHERE snowfall = 0 GROUP BY 1 ORDER BY sort_key
""").df()
print(rain[["bucket", "hours", "rel", "ebike_share", "member_share"]].round(2).to_string(index=False))

fig, ax = plt.subplots(figsize=(7, 3.4))
bars = ax.bar(rain.bucket, rain.rel * 100, color=BLUE, width=0.6)
ax.bar_label(bars, labels=[f"{v:.0%}" for v in rain.rel], padding=3, color=INK, fontsize=9)
ax.axhline(100, color=INK_2, linewidth=0.8, linestyle=(0, (3, 3)))
ax.set_title("Rides vs. a typical dry hour, by rainfall")
ax.set_xlabel("Precipitation in the hour (mm; 2.5 mm ≈ 0.1 in)")
ax.set_ylabel("% of typical")
ax.set_ylim(0, 120)
ax.grid(axis="x", visible=False)
save(fig, "03_rain_effect.png")

# %%
cold = con.execute("""
    WITH yearly AS (   -- baseline across the whole year, so temperature isn't absorbed by month
        SELECT h, day_type, median(rides) AS typical FROM hours
        WHERE precipitation = 0 GROUP BY ALL
    )
    SELECT floor((apparent_temperature * 9 / 5 + 32) / 10) * 10 AS feels_like_f,
           count(*) AS hours, median(rides / nullif(typical, 0)) AS rel
    FROM hours JOIN yearly USING (h, day_type)
    WHERE precipitation = 0 AND h BETWEEN 6 AND 22
    GROUP BY 1 HAVING count(*) >= 30 ORDER BY 1
""").df()
print(cold.round(2).to_string(index=False))

fig, ax = plt.subplots(figsize=(7, 3.4))
labels = [f"{t:.0f}s".replace("-", "−") for t in cold.feels_like_f]
bars = ax.bar(labels, cold.rel * 100, color=BLUE, width=0.6)
ax.axhline(100, color=INK_2, linewidth=0.8, linestyle=(0, (3, 3)))
ax.set_title("Dry-hour rides vs. the year's typical hour, by feels-like temperature")
ax.set_xlabel("Feels-like temperature (°F, by decade)")
ax.set_ylabel("% of typical")
ax.grid(axis="x", visible=False)
save(fig, "04_temperature_effect.png")

# %% [markdown]
# ## Stations: who drains and who fills at rush hour?
#
# `am_net` = weekday arrivals − departures, 07:00–09:59, per day.
# Negative: the station loses bikes (hard to find a bike).
# Positive: it gains bikes (hard to find a dock).

# %%
stations = json.loads((ROOT / "outputs" / "stations.json").read_text())["stations"]
active = [s for s in stations if s["active"] and s["capacity"]]
for key, label in (("am_net", "Weekday 7–10am"), ("pm_net", "Weekday 4–7pm")):
    ranked = sorted(active, key=lambda s: s[key])
    print(f"\n{label}: biggest drains (bikes lost / day, capacity)")
    for s in ranked[:5]:
        print(f"  {s[key]:7.1f}  cap {s['capacity']:>3}  {s['name']}")
    print(f"{label}: biggest fills")
    for s in ranked[::-1][:5]:
        print(f"  {s[key]:+7.1f}  cap {s['capacity']:>3}  {s['name']}")
    over = [s for s in active if abs(s[key]) > s["capacity"]]
    print(f"{len(over)} stations swing by more than their capacity in this window")

# %%
lng = np.array([s["lng"] for s in active])
lat = np.array([s["lat"] for s in active])
net = np.array([s["am_net"] for s in active])
volume = np.array([s["dep_per_day"] + s["arr_per_day"] for s in active])
order = np.argsort(np.abs(net))  # draw the strongest last, on top

lim = np.percentile(np.abs(net), 98)
cmap = LinearSegmentedColormap.from_list(
    "drain_fill", ["#b3292a", "#ec4647", "#efefef", "#338ced", "#1757ac"])
fig, ax = plt.subplots(figsize=(7, 8.5))
sc = ax.scatter(lng[order], lat[order], c=net[order], cmap=cmap,
                norm=TwoSlopeNorm(0, -lim, lim), s=4 + volume[order] / 25,
                edgecolors="white", linewidths=0.4)
ax.set_aspect(1 / np.cos(np.radians(40.73)))
ax.set_axis_off()
ax.set_title("Weekday morning rush (7–10am): where bikes drain and pile up")
cb = fig.colorbar(sc, ax=ax, shrink=0.5, pad=0.01)
cb.outline.set_visible(False)
cb.set_label("net bikes per morning  (red = drains, blue = fills)", color=INK_2)
save(fig, "05_am_rush_map.png")

# %%
plt.close("all")
