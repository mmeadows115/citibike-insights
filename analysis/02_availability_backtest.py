# %% [markdown]
# # 02 · Can we predict whether enough bikes, e-bikes or docks will still be there?
#
# The app needs: "this station shows 4 bikes, we need 3, and we're 10 minutes
# away. What are the odds?" This compares three answers on real snapshots:
#
# 1. **count only**: how often stations with N bikes still had enough later
#    (the same answer for every station).
# 2. **station model**: bikes leave and arrive at random (Poisson) at the rates
#    this station usually sees at this hour, from a year of trips.
# 3. **calibrated**: the station model, stretched or shrunk to match what
#    snapshots show really happens (two numbers for stations that are short
#    right now, two for the rest).
#
# Each is fitted separately for groups of 1 to 6 and for 5 to 30 minutes ahead,
# on the earlier days, and scored on later days it has not seen. Only the latest
# five weeks of snapshots are used, so the fit follows the season.
#
#     .venv/bin/python analysis/02_availability_backtest.py            # save if it passes
#     .venv/bin/python analysis/02_availability_backtest.py --force    # save regardless
#
# .github/workflows/refit.yml runs this every week. A new fit is saved only if,
# on the unseen days, it beats the count alone and is not clearly worse than the
# fit already in use.
#
# Needs: pipeline/snapshots.py, pipeline/station_profiles.py
# Writes: outputs/availability_model.json (fitted numbers the app uses)

# %%
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path.cwd()
sys.path.insert(0, str(ROOT / "pipeline"))
from day_types import is_weekend_sql  # noqa: E402

HORIZONS = (5, 10, 15, 20, 25, 30)  # minutes ahead; multiples of the snapshot interval
GROUPS = (1, 2, 3, 4, 5, 6)  # bikes or docks needed
SPARE = 4  # stations with more than this many to spare are ~100% whatever the method
RATE_SCALES = (0.7, 0.85, 1.0, 1.2)
STALE_CHECK = 5  # minutes of data age to test ignoring; the snapshot interval
WINDOW_DAYS = 35  # snapshots older than this are ignored
MAX_TEST_DAYS = 7  # one of each day of the week, once there are enough snapshots
TOLERANCE = 1.02  # a new fit may be up to 2% worse than the current one before it is refused

# What is counted -> its name in the model file, and the rates at which it goes
# and comes back. A bike leaving opens a dock, so docks use the bike rates swapped.
# E-bikes use the station's rates times the e-bike share of its rides.
KINDS = {
    "bikes": ("bike", "dep", "arr"),
    "ebikes": ("ebike", "ebike_dep", "ebike_arr"),
    "docks": ("dock", "arr", "dep"),
}
MODEL_FILE = ROOT / "outputs" / "availability_model.json"
CURRENT = json.loads(MODEL_FILE.read_text()) if MODEL_FILE.exists() else {}

PROFILES = json.loads((ROOT / "outputs" / "station_profiles.json").read_text())["profiles"]
RATES = {k: np.array([[p[t][k] for t in ("weekday", "weekend")] for p in PROFILES.values()])
         for k in ("dep", "arr")}  # each: station, day type, hour
SHARE = np.array([p["ebike_share"] for p in PROFILES.values()])[:, None, None]
RATES |= {f"ebike_{k}": RATES[k] * SHARE for k in ("dep", "arr")}


def connect():
    con = duckdb.connect()
    con.execute("SET threads = 2")
    con.register("ids", pd.DataFrame({"id": list(PROFILES), "i": range(len(PROFILES))}))
    con.execute(f"""
        CREATE TABLE snaps AS
        SELECT ids.i, round(x.snapshot_ts / 300)::BIGINT AS slot,
               to_timestamp(x.snapshot_ts) AT TIME ZONE 'America/New_York' AS et,
               x.num_bikes_available AS bikes, x.num_ebikes_available AS ebikes,
               x.num_docks_available AS docks
        FROM '{ROOT}/data/snapshots/date=*/station_status.parquet' x
        JOIN '{ROOT}/data/snapshots/stations.parquet' s USING (station_id)
        JOIN ids ON ids.id = s.short_name
        WHERE x.is_installed = 1 AND x.is_renting = 1 AND x.is_returning = 1
          AND x.snapshot_ts > (SELECT max(snapshot_ts) - {WINDOW_DAYS} * 86400
                               FROM '{ROOT}/data/snapshots/date=*/station_status.parquet')
    """)
    return con


def split_days(con):
    days = [d for (d,) in con.execute("SELECT DISTINCT et::DATE FROM snaps ORDER BY 1").fetchall()]
    if len(days) < 4:
        sys.exit(f"Only {len(days)} day(s) of snapshots; need at least 4 to fit and test.")
    first_test = max(int(np.ceil(len(days) * 0.6)), len(days) - MAX_TEST_DAYS)
    return days[0], days[first_test], days[-1]


# %% [markdown]
# ## The station model

# %%
def poisson_pmf(lam, terms):
    k = np.arange(terms)
    log_fact = np.concatenate([[0.0], np.cumsum(np.log(np.arange(1, terms)))])
    return np.exp(k * np.log(np.maximum(lam, 1e-9))[:, None] - lam[:, None] - log_fact)


def p_enough(spare, lam_out, lam_in):
    """P(taken - returned <= spare), both Poisson. spare = there now - needed.

    Negative spare means the station is short now and must gain some first.
    """
    result = np.empty(len(spare))
    busy = np.maximum(lam_out, lam_in) > 4  # few stations; they need many more terms
    for rows, terms in ((~busy, 24), (busy, 100)):
        if not rows.any():
            continue
        out, inn = poisson_pmf(lam_out[rows], terms), poisson_pmf(lam_in[rows], terms)
        at_least = np.concatenate([np.cumsum(inn[:, ::-1], axis=1)[:, ::-1],
                                   np.zeros((rows.sum(), 1))], axis=1)  # P(returned >= j)
        need = np.clip(np.arange(terms)[None, :] - spare[rows][:, None], 0, terms)
        result[rows] = (out * np.take_along_axis(at_least, need, axis=1)).sum(axis=1)
    return np.clip(result, 1e-4, 1 - 1e-4)


def logit(p):
    return np.log(p / (1 - p))


def calib_features(p, spare):
    """Separate offset and slope for stations that are short now, and for all others."""
    short, lp = (spare < 0).astype(float), logit(p)
    return np.column_stack([short, short * lp, 1 - short, (1 - short) * lp])


def fit_logistic(X, hits, tries, ridge=1e-3):
    """Newton's method for grouped logistic regression."""
    w = np.zeros(X.shape[1])
    for _ in range(50):
        p = 1 / (1 + np.exp(-X @ w))
        grad = X.T @ (hits - tries * p) - ridge * w
        hess = (X * (tries * p * (1 - p))[:, None]).T @ X + ridge * np.eye(len(w))
        step = np.linalg.solve(hess, grad)
        w += step
        if np.abs(step).max() < 1e-8:
            break
    return w


def log_loss(p, hits, tries):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return -(hits * np.log(p) + (tries - hits) * np.log(1 - p)).sum() / tries.sum()


# %% [markdown]
# ## Fit and score one combination of bikes/docks and minutes ahead

# %%
def run(kind: str, minutes: int) -> dict:
    con = connect()
    _, split, _ = split_days(con)
    later = ", ".join(f"sum((z.{kind} >= {g})::INT)::DOUBLE AS hits{g}" for g in GROUPS)
    df = con.execute(f"""
        SELECT a.i, hour(a.et) AS h, {is_weekend_sql("a.et")}::INT AS we, a.{kind} AS n,
               (a.et::DATE >= DATE '{split}') AS test, count(*)::DOUBLE AS tries, {later}
        FROM snaps a JOIN snaps z ON z.i = a.i AND z.slot = a.slot + {minutes // 5}
        WHERE a.{kind} <= {max(GROUPS) + SPARE}
        GROUP BY ALL
    """).df()
    key, goes, comes = KINDS[kind]
    out, inn = RATES[goes][df.i, df.we, df.h], RATES[comes][df.i, df.we, df.h]

    results = {}
    for g in GROUPS:
        m = ((df.n - g) <= SPARE).to_numpy()
        spare, tries = (df.n[m] - g).to_numpy(), df.tries[m].to_numpy()
        hits, tr = df[f"hits{g}"][m].to_numpy(), ~df.test[m].to_numpy()
        te, o, i = ~tr, out[m], inn[m]

        table = pd.DataFrame({"s": spare[tr], "h": hits[tr], "t": tries[tr]}).groupby("s").sum()
        p_count = (table.h / table.t).reindex(spare).to_numpy()

        t = minutes / 60
        by_scale = {s: p_enough(spare, o * t * s, i * t * s) for s in RATE_SCALES}
        scale = min(RATE_SCALES, key=lambda s: log_loss(by_scale[s][tr], hits[tr], tries[tr]))
        w = fit_logistic(calib_features(by_scale[scale][tr], spare[tr]), hits[tr], tries[tr])
        p_cal = 1 / (1 + np.exp(-calib_features(by_scale[scale], spare) @ w))

        # The fit in use now, on the same unseen days.
        old, old_loss = CURRENT.get(key, {}).get(str(g), {}).get(str(minutes)), None
        if old:
            p_old = p_enough(spare[te], o[te] * t * old["scale"], i[te] * t * old["scale"])
            z = calib_features(p_old, spare[te]) @ np.array(old["short"] + old["enough"])
            old_loss = log_loss(1 / (1 + np.exp(-z)), hits[te], tries[te])

        results[g] = {
            "fit": {"scale": scale, "short": [round(x, 3) for x in w[:2].tolist()],
                    "enough": [round(x, 3) for x in w[2:].tolist()]},
            "loss": [log_loss(p[te], hits[te], tries[te])
                     for p in (p_count, by_scale[scale], p_cal)],
            "current_loss": old_loss,
            "test": (p_cal[te], p_count[te], hits[te], tries[te], spare[te], o[te], i[te]),
        }
    return {"kind": kind, "minutes": minutes, "groups": results}


def main():
    con = connect()
    first, split, last = split_days(con)
    print(f"train {first} up to {split}, test {split} to {last}")

    tasks = [(k, m) for k in KINDS for m in HORIZONS]
    with ProcessPoolExecutor(4) as pool:
        runs = {(r["kind"], r["minutes"]): r["groups"] for r in pool.map(run, *zip(*tasks))}

    model = {"trained_from": str(first), "trained_before": str(split), "tested_to": str(last)}
    # Smallest and largest cut in error against the count alone, quoted on the page.
    model["gain"] = {}
    for kind, (key, _, _) in KINDS.items():
        cuts = [1 - x["loss"][2] / x["loss"][0] for m in HORIZONS for x in runs[kind, m].values()]
        model["gain"][key] = [round(min(cuts), 3), round(max(cuts), 3)]
    # Forecast against what happened, in steps of 10 points, for the page's accuracy
    # graph: 10 minutes ahead, unseen days, all group sizes together.
    model["check"] = {"minutes": 10}
    for kind, (key, _, _) in KINDS.items():
        parts = [x["test"] for x in runs[kind, 10].values()]
        p, hits, tries = (np.concatenate([x[j] for x in parts]) for j in (0, 2, 3))
        step = np.minimum((p * 10).astype(int), 9)
        model["check"][key] = [
            [round(float((p[b] * tries[b]).sum() / tries[b].sum()), 3),
             round(float(hits[b].sum() / tries[b].sum()), 3), int(tries[b].sum())]
            if tries[b := step == d].sum() >= 200 else None for d in range(10)]
        model[key] = {str(g): {str(m): runs[kind, m][g]["fit"] for m in HORIZONS} for g in GROUPS}

    print("\nLog loss on unseen days, count only > calibrated (lower is better)")
    print(f"{'':6}{'needed':>7}" + "".join(f"{f'{m} min':>22}" for m in (5, 10, 20, 30)))
    for kind in KINDS:
        for g in GROUPS:
            cells = ""
            for m in (5, 10, 20, 30):
                c, _, cal = runs[kind, m][g]["loss"]
                cells += f"{f'{c:.3f} > {cal:.3f} {1 - cal / c:5.1%}':>22}"
            print(f"{kind:6}{g:>7}{cells}")

    # When the model says 70%, does it happen 70% of the time?
    edges = [0, .05, .2, .4, .6, .8, .9, .95, .99, 1.0001]
    for kind in KINDS:
        for label, groups in (("1", (1,)), ("2 to 6", GROUPS[1:])):
            parts = [runs[kind, 10][g]["test"] for g in groups]
            p, hits, tries = (np.concatenate([x[j] for x in parts]) for j in (0, 2, 3))
            row = []
            for lo, hi in zip(edges, edges[1:]):
                b = (p >= lo) & (p < hi)
                if tries[b].sum() >= 200:
                    row.append(f"{(p[b] * tries[b]).sum() / tries[b].sum():.0%}→"
                               f"{hits[b].sum() / tries[b].sum():.0%}")
            print(f"\n{kind}, need {label}, 10 min ahead, predicted→actual: " + "  ".join(row))

    # Quiet vs busy stations showing exactly as many as you need.
    print("\nExactly enough now; still enough 10 minutes later (actual / model / count only)")
    for kind in KINDS:
        for g in (1, 2, 4):
            p, pc, hits, tries, spare, out, _ = runs[kind, 10][g]["test"]
            cells = []
            for label, m in (("quiet", out < 2), ("medium", (out >= 2) & (out < 10)),
                             ("busy", out >= 10)):
                m = m & (spare == 0)
                c = tries[m].sum()
                cells.append(f"{label} {hits[m].sum() / c:.0%}/{(p[m] * tries[m]).sum() / c:.0%}/"
                             f"{(pc[m] * tries[m]).sum() / c:.0%} (n={int(c):,})")
            print(f"  {kind}, need {g}: " + "   ".join(cells))

    # Does the age of the count matter? Predict 10 minutes ahead, then score it
    # against what happened 15 minutes ahead: that is a 10-minute walk using a
    # 5-minute-old count and not saying so.
    print(f"\nIgnoring {STALE_CHECK}-minute-old data on a 10-minute walk (log loss)")
    for kind in KINDS:
        for g in (1, 3):
            honest = runs[kind, 10 + STALE_CHECK][g]
            _, _, hits, tries, spare, o, i = honest["test"]
            f = runs[kind, 10][g]["fit"]
            t = f["scale"] * 10 / 60
            z = calib_features(p_enough(spare, o * t, i * t), spare) @ np.array(f["short"] + f["enough"])
            p = 1 / (1 + np.exp(-z))
            ignored, counted = log_loss(p, hits, tries), honest["loss"][2]
            busy = (spare == 0) & (o >= 10)
            c = tries[busy].sum()
            print(f"  {kind}, need {g}: ignored {ignored:.4f}, counted {counted:.4f} "
                  f"({ignored / counted - 1:+.1%}). Busy station, exactly enough now: ignoring it "
                  f"says {(p[busy] * tries[busy]).sum() / c:.0%}, counting it says "
                  f"{(honest['test'][0][busy] * tries[busy]).sum() / c:.0%}, "
                  f"actual {hits[busy].sum() / c:.0%}")

    # Save the new fit only if it holds up on days it has not seen.
    print("\nChecks on unseen days (average log loss over group sizes and minutes ahead)")
    problems = []
    for kind in KINDS:
        cells = [runs[kind, m][g] for m in HORIZONS for g in GROUPS]
        count, new = (np.mean([c["loss"][j] for c in cells]) for j in (0, 2))
        line = f"  {kind:7} count only {count:.4f}, new fit {new:.4f}"
        if new >= count:
            problems.append(f"{kind}: the new fit is no better than the count alone")
        if all(c["current_loss"] is not None for c in cells):
            current = np.mean([c["current_loss"] for c in cells])
            line += f", current fit {current:.4f}"
            if new > current * TOLERANCE:
                problems.append(f"{kind}: the new fit is {new / current - 1:.1%} worse than the current one")
        print(line)
    if problems and "--force" not in sys.argv:
        sys.exit("\nNot saved. " + "; ".join(problems) + ". Use --force to save anyway.")
    MODEL_FILE.write_text(json.dumps(model, indent=1))
    print(f"\nwrote {MODEL_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
