# %% [markdown]
# # 03 · Map and figure for the projects page on mattmeadows.online
#
# Draws two small SVGs from the station patterns and writes them into the page,
# between its `<!-- map -->` and `<!-- hours -->` markers:
#
# - **map**: bikes each station loses or gains on an average weekday, 7 to 10 am
# - **hours**: rides started per hour, average weekday and weekend day
#
#     .venv/bin/python analysis/03_site_figures.py ../personal-website/projects.html
#
# Needs: outputs/stations.json, outputs/station_profiles.json
# Colors and fonts come from the site's own style.css.

# %%
import json
import math
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = json.loads((ROOT / "outputs" / "stations.json").read_text())
PROFILES = json.loads((ROOT / "outputs" / "station_profiles.json").read_text())["profiles"]


# %%
def station_map() -> str:
    # The core of the system. Beyond it, few stations change much on a weekday morning.
    west, east, south, north = -74.03, -73.87, 40.655, 40.838
    stations = [s for s in SOURCE["stations"]
                if s["active"] and west <= s["lng"] <= east and south <= s["lat"] <= north]
    squeeze = math.cos(math.radians((south + north) / 2))  # a degree of longitude is shorter here
    pad, width = 16, 800
    scale = (width - 2 * pad) / ((east - west) * squeeze)
    height = round((north - south) * scale + 2 * pad)

    def xy(lat, lng):
        return round(pad + (lng - west) * squeeze * scale), round(pad + (north - lat) * scale)

    # Every station is a square; its size says how many bikes, its color which way.
    groups = {name: [] for name in ("even", "lose-1", "gain-1", "lose-2", "gain-2", "lose-3", "gain-3")}
    for s in stations:
        net = s["am_net"]
        size = 0 if abs(net) < 3 else 1 if abs(net) < 10 else 2 if abs(net) < 30 else 3
        name = f"{'gain' if net > 0 else 'lose'}-{size}" if size else "even"
        groups[name].append(xy(s["lat"], s["lng"]))
    paths = "".join(f'<path class="{name}" d="{"".join(f"M{x} {y}h0" for x, y in sorted(points))}"/>'
                    for name, points in groups.items())

    places = [("manhattan", 40.787, -74.021), ("brooklyn", 40.664, -74.026),
              ("queens", 40.733, -73.892), ("bronx", 40.829, -73.892)]
    labels = "".join('<text x="{}" y="{}">{}</text>'.format(*xy(lat, lng), name) for name, lat, lng in places)
    lose = sum(s["am_net"] <= -3 for s in stations)
    gain = sum(s["am_net"] >= 3 for s in stations)
    return (f'<svg class="station-map" viewBox="0 0 {width} {height}" role="img" aria-label="Map of '
            f'{len(stations):,} Citi Bike stations in and around Manhattan. On weekday mornings {lose} lose at least 3 bikes, many in the East '
            f'Village and Hell\'s Kitchen, and {gain} gain at least 3, many in Midtown and Tribeca.">{paths}{labels}</svg>')


# %%
def hours_chart() -> str:
    rides = {t: [sum(p[t]["dep"][h] for p in PROFILES.values()) for h in range(24)]
             for t in ("weekday", "weekend")}
    width, height, left, right, top, bottom = 480, 260, 40, 10, 26, 28
    step = 5000
    y_max = math.ceil(max(max(v) for v in rides.values()) / step) * step

    def x(h):
        return left + h / 23 * (width - left - right)

    def y(v):
        return height - bottom - v / y_max * (height - top - bottom)

    out = ""
    for v in range(0, y_max + 1, step):
        out += (f'<line class="grid" x1="{left}" x2="{width - right}" y1="{y(v):.1f}" y2="{y(v):.1f}"/>'
                f'<text x="{left - 6}" y="{y(v) + 4:.1f}" text-anchor="end">{f"{v // 1000}k" if v else 0}</text>')
    for h, name in ((0, "12 am"), (6, "6 am"), (12, "12 pm"), (18, "6 pm")):
        out += f'<text x="{x(h):.1f}" y="{height - 8}" text-anchor="{"start" if h == 0 else "middle"}">{name}</text>'
    peaks = {}
    for t, values in rides.items():
        points = " ".join(f"{x(h):.1f},{y(v):.1f}" for h, v in enumerate(values))
        out += f'<polyline class="{t}" points="{points}"/>'
        peaks[t] = max(range(24), key=values.__getitem__)
    h = peaks["weekday"]
    out += f'<text x="{x(h):.1f}" y="{y(rides["weekday"][h]) - 8:.1f}" text-anchor="middle">weekday</text>'
    out += f'<text x="{x(13.2):.1f}" y="{y(max(rides["weekend"])) - 10:.1f}" text-anchor="middle">weekend</text>'

    def clock(h):
        return f"{h % 12 or 12} {'am' if h < 12 else 'pm'}"

    return (f'<svg class="hours" viewBox="0 0 {width} {height}" role="img" aria-label="Rides started per hour. '
            f'Weekdays peak at 8 am with {rides["weekday"][8]:,.0f} and at {clock(h)} with '
            f'{rides["weekday"][h]:,.0f}. Weekends have one peak, {rides["weekend"][peaks["weekend"]]:,.0f} '
            f'at {clock(peaks["weekend"])}.">{out}</svg>')


# %%
def main():
    page = Path(sys.argv[1])
    html = page.read_text()
    period = " to ".join(f"{date.fromisoformat(d):%b %Y}" for d in SOURCE["meta"]["period"])
    for name, content in (("map", station_map()), ("hours", hours_chart()), ("period", period)):
        html, n = re.subn(rf"(<!-- {name} -->).*?(<!-- /{name} -->)", lambda m: m[1] + content + m[2], html, flags=re.S)
        if n != 1:
            sys.exit(f"{page} needs exactly one <!-- {name} --> ... <!-- /{name} --> pair; found {n}")
    page.write_text(html)
    print(f"updated {page} ({len(html) / 1000:.0f} KB), trips {period}")


if __name__ == "__main__":
    main()
