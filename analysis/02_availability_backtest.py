# %% [markdown]
# # 02 · Can we predict whether a bike (or dock) will still be there?
#
# The app needs: "this station shows 2 bikes now, you're a 10-minute walk away,
# what are the odds one is left?" This compares three answers on real snapshots:
#
# 1. **count only**: how often stations with N bikes still had one later
#    (the same answer for every station).
# 2. **station model**: bikes leave and arrive at random (Poisson) at the rates
#    this station usually sees at this hour, from a year of trips.
# 3. **calibrated**: the station model, stretched or shrunk to match what
#    snapshots show really happens (two numbers for empty stations, two for the rest).
#
# Trained on the earlier days and scored on the later ones, so no model is
# graded on data it has seen.
#
#     .venv/bin/python analysis/02_availability_backtest.py
#
# Needs: pipeline/snapshots.py, pipeline/station_profiles.py
# Writes: outputs/availability_model.json (fitted numbers the app uses)

# %%
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent if "__file__" in globals() else Path.cwd()
HORIZONS = (5, 10, 15, 20)  # minutes ahead; multiples of the 5-minute snapshot interval
MAX_N = 5  # above this the answer is ~100% whatever the method
RATE_SCALES = (0.3, 0.5, 0.7, 0.85, 1.0, 1.2, 1.5, 2.0)
K = 40  # Poisson terms; plenty for 20 minutes at the busiest station

con = duckdb.connect()

# %% [markdown]
# ## Load snapshots and typical hourly rates

# %%
con.execute(f"""
    CREATE TABLE snaps AS
    SELECT s.short_name AS id,
           round(x.snapshot_ts / 300)::BIGINT AS slot,
           to_timestamp(x.snapshot_ts) AT TIME ZONE 'America/New_York' AS et,
           x.num_bikes_available AS bikes,
           x.num_docks_available AS docks
    FROM '{ROOT}/data/snapshots/date=*/station_status.parquet' x
    JOIN '{ROOT}/data/snapshots/stations.parquet' s USING (station_id)
    WHERE x.is_installed = 1 AND x.is_renting = 1 AND x.is_returning = 1
""")
profiles = json.loads((ROOT / "outputs" / "station_profiles.json").read_text())["profiles"]
ids = {sid: i for i, sid in enumerate(profiles)}
rates = np.array([[[p[t][k] for t in ("weekday", "weekend")] for k in ("dep", "arr")]
                  for p in profiles.values()])  # station, dep/arr, day type, hour
con.register("id_map", pd.DataFrame({"id": list(ids), "i": range(len(ids))}))

days = [d for (d,) in con.execute("SELECT DISTINCT et::DATE FROM snaps ORDER BY 1").fetchall()]
split = days[int(np.ceil(len(days) * 0.6))]
print(f"{len(days)} local days; train before {split}, test from {split}")


# %%
def pairs(kind: str, minutes: int) -> dict[str, np.ndarray]:
    """Grouped (station, hour, day type, count now) -> tries and successes later."""
    return con.execute(f"""
        SELECT m.i, hour(a.et) AS h, (dayofweek(a.et) IN (0, 6))::INT AS we,
               a.{kind} AS n, (a.et::DATE >= DATE '{split}')::INT AS test,
               count(*) AS tries, sum((z.{kind} >= 1)::INT) AS hits
        FROM snaps a
        JOIN snaps z ON z.id = a.id AND z.slot = a.slot + {minutes // 5}
        JOIN id_map m ON m.id = a.id
        WHERE a.{kind} <= {MAX_N}
        GROUP BY ALL
    """).fetchnumpy()


LOG_FACT = np.concatenate([[0.0], np.cumsum(np.log(np.arange(1, K)))])


def poisson_pmf(lam: np.ndarray) -> np.ndarray:
    k = np.arange(K)
    return np.exp(k * np.log(np.maximum(lam, 1e-9))[:, None] - lam[:, None] - LOG_FACT)


def p_available(n, lam_out, lam_in):
    """P(at least one left) = P(taken - returned <= n - 1), both Poisson."""
    out, inn = poisson_pmf(lam_out), poisson_pmf(lam_in)
    at_least = np.concatenate([np.cumsum(inn[:, ::-1], axis=1)[:, ::-1],
                               np.zeros((len(n), 1))], axis=1)  # P(returned >= j)
    need = np.clip(np.arange(K)[None, :] - n[:, None] + 1, 0, K)
    return np.clip((out * np.take_along_axis(at_least, need, axis=1)).sum(axis=1), 1e-4, 1 - 1e-4)


def log_loss(p, hits, tries):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return -(hits * np.log(p) + (tries - hits) * np.log(1 - p)).sum() / tries.sum()


def fit_logistic(X, hits, tries, ridge=1e-3):
    """Newton's method for grouped logistic regression."""
    w = np.zeros(X.shape[1])
    for _ in range(30):
        p = 1 / (1 + np.exp(-X @ w))
        grad = X.T @ (hits - tries * p) - ridge * w
        hess = (X * (tries * p * (1 - p))[:, None]).T @ X + ridge * np.eye(len(w))
        step = np.linalg.solve(hess, grad)
        w += step
        if np.abs(step).max() < 1e-8:
            break
    return w


def logit(p):
    return np.log(p / (1 - p))


def calib_features(p, n):
    """Separate offset and slope for stations at zero now, and for all others."""
    z, lp = (n == 0).astype(float), logit(p)
    return np.column_stack([z, z * lp, 1 - z, (1 - z) * lp])


# %% [markdown]
# ## Compare the three methods

# %%
model = {"trained_from": str(days[0]), "trained_before": str(split), "max_n": MAX_N, "bike": {}, "dock": {}}
print(f"\n{'':14}{'log loss on unseen days (lower is better)':>44}")
print(f"{'':14}{'count only':>12}{'station':>10}{'calib.':>9}{'gain':>8}   rate scale")
calibration = {}
for kind, key in (("bikes", "bike"), ("docks", "dock")):
    for minutes in HORIZONS:
        g = pairs(kind, minutes)
        g = {k: np.asarray(v, dtype=float) for k, v in g.items()}
        i, h, we, n = (g[k].astype(int) for k in ("i", "h", "we", "n"))
        tries, hits, tr = g["tries"], g["hits"], g["test"] == 0
        te = ~tr
        dep, arr = rates[i, 0, we, h], rates[i, 1, we, h]
        # A bike leaving opens a dock, so docks use the same rates the other way round.
        out, inn = (dep, arr) if kind == "bikes" else (arr, dep)

        table = np.array([hits[tr & (n == j)].sum() / tries[tr & (n == j)].sum()
                          for j in range(MAX_N + 1)])
        p_count = np.clip(table[n], 1e-4, 1 - 1e-4)

        t = minutes / 60
        by_scale = {s: p_available(n, out * t * s, inn * t * s) for s in RATE_SCALES}
        scale = min(RATE_SCALES, key=lambda s: log_loss(by_scale[s][tr], hits[tr], tries[tr]))
        p_station = by_scale[scale]

        X = calib_features(p_station, n)
        w = fit_logistic(X[tr], hits[tr], tries[tr])
        p_cal = 1 / (1 + np.exp(-X @ w))

        L = [log_loss(p[te], hits[te], tries[te]) for p in (p_count, p_station, p_cal)]
        print(f"{key} {minutes:>2} min   {L[0]:>12.4f}{L[1]:>10.4f}{L[2]:>9.4f}"
              f"{1 - L[2] / L[0]:>8.1%}   {scale}")
        model[key][str(minutes)] = {"scale": scale, "zero": [round(x, 3) for x in w[:2]],
                                    "some": [round(x, 3) for x in w[2:]]}
        calibration[key, minutes] = (p_count[te], p_cal[te], hits[te], tries[te], n[te],
                                     out[te])

# %% [markdown]
# ## Is it honest? When the model says 70%, does it happen 70% of the time?

# %%
edges = np.array([0, .1, .3, .5, .7, .8, .9, .95, .99, 1.0001])
for key in ("bike", "dock"):
    _, p, hits, tries, n, _ = calibration[key, 10]
    print(f"\n{key}, 10 minutes ahead, unseen days")
    print(f"  {'predicted':>12}{'actual':>9}{'cases':>10}")
    for lo, hi in zip(edges, edges[1:]):
        m = (p >= lo) & (p < hi)
        if tries[m].sum() >= 200:
            print(f"  {(p[m] * tries[m]).sum() / tries[m].sum():>11.0%}"
                  f"{hits[m].sum() / tries[m].sum():>9.0%}{int(tries[m].sum()):>10,}")

# %% [markdown]
# ## Where it matters: quiet vs busy stations showing the same count

# %%
for key in ("bike", "dock"):
    pc, p, hits, tries, n, out = calibration[key, 10]
    print(f"\n{key}, 10 minutes ahead, by how fast the station usually loses them")
    for j in (1, 2, 3):
        for label, m in (("quiet (<2/h)", out < 2), ("medium (2-10/h)", (out >= 2) & (out < 10)),
                         ("busy (10+/h)", out >= 10)):
            m = m & (n == j)
            c = tries[m].sum()
            if c:
                print(f"  {j} now, {label:<16} actual {hits[m].sum() / c:>4.0%}   "
                      f"model {(p[m] * tries[m]).sum() / c:>4.0%}   "
                      f"count only {(pc[m] * tries[m]).sum() / c:>4.0%}   ({int(c):,} cases)")

(ROOT / "outputs" / "availability_model.json").write_text(json.dumps(model, indent=1))
print("\nwrote outputs/availability_model.json")
