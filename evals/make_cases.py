"""Plant anomalies with known causes into copies of real Olist weeks.

    python evals/make_cases.py --split dev    # 60 cases, used to tune thresholds
    python evals/make_cases.py --split test   # 60 cases, only for reporting results

Each case gets its own schema (case_test_001) holding eight normal weeks plus the altered week, and an event log of
synthetic notes: usually the note behind each planted cause, always several misleading ones (see evals/notes.py).
The answers go to evals/truth_<split>.json, which the agent has no access to.
"""
import argparse, io, json, sys, uuid
from datetime import date, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from investigator import analysis, db
from evals.notes import make_notes

KINDS = ["volume_drop", "volume_spike", "order_value", "cancellations", "slow_dispatch", "slow_transit",
         "bad_reviews", "late_reviews", "two_dimension", "broad", "two_causes", "two_causes"]
SPLITS = {"dev": (6, 11), "test": (5, 2027)}  # cases per entry above, random seed
METRIC = {"slow_dispatch": "late_rate", "slow_transit": "late_rate", "bad_reviews": "avg_review", "late_reviews": "avg_review"}
DRIVER = {"volume_drop": "order_volume", "volume_spike": "order_volume", "order_value": "order_value",
          "cancellations": "cancellations", "slow_dispatch": "seller_dispatch", "slow_transit": "carrier_transit",
          "bad_reviews": "order_experience", "late_reviews": "late_delivery", "two_dimension": "order_volume",
          "broad": "broad_based"}
DIMS = {"slow_dispatch": ["seller_id", "seller_state", "category"], "slow_transit": ["customer_state", "seller_state"]}
ALL_DIMS = ["customer_state", "seller_state", "seller_id", "category", "payment_type"]
MIN_IMPACT = {"revenue": 0.08, "late_rate": 0.02, "avg_review": 0.08}  # relative; percentage points; stars


def value(df, metric):
    if metric == "revenue":
        return df.order_value[df.is_canceled == 0].sum()
    return df.is_late.mean() if metric == "late_rate" else df.review_score.mean()


def add_delay(df, idx, col, rng):
    extra = rng.uniform(8, 25, len(idx))
    df.loc[idx, col] += extra
    df.loc[idx, "days_vs_promise"] += extra
    df.loc[idx, "is_late"] = (df.loc[idx, "days_vs_promise"] > 0).astype(float)
    late = idx[(df.loc[idx, "is_late"] == 1).to_numpy()]
    df.loc[late, "review_score"] = np.minimum(df.loc[late, "review_score"], rng.integers(1, 4, len(late)))


def plant(week_df, kind, mask, rng):
    df = week_df.copy()
    idx = df.index[mask]
    some = lambda lo, hi: rng.permutation(idx)[:int(len(idx) * rng.uniform(lo, hi))]
    if kind in ("volume_drop", "two_dimension"):
        return df.drop(some(0.6, 0.95))
    if kind == "broad":
        return df.drop(some(0.2, 0.45))
    if kind == "volume_spike":
        extra = df.loc[rng.choice(idx, int(len(idx) * rng.uniform(1.5, 5)))].copy()
        extra["order_id"] = [uuid.UUID(bytes=rng.bytes(16)).hex for _ in range(len(extra))]
        return pd.concat([df, extra])
    if kind == "order_value":
        df.loc[idx, "order_value"] *= rng.choice([rng.uniform(0.25, 0.5), rng.uniform(1.8, 3.0)])
    elif kind == "cancellations":
        hit = pd.Index(some(0.5, 0.9))
        df.loc[hit, "is_canceled"] = 1
        df.loc[hit, ["is_late", "dispatch_days", "transit_days", "days_vs_promise"]] = np.nan
    elif kind == "bad_reviews":
        hit = pd.Index(some(0.6, 0.9))
        hit = hit[df.loc[hit, "review_score"].notna()]
        df.loc[hit, "review_score"] = rng.integers(1, 3, len(hit)).astype(float)
    else:
        hit = pd.Index(some(0.6, 0.95))
        hit = hit[df.loc[hit, "is_late"].notna()]
        add_delay(df, hit, "dispatch_days" if kind == "slow_dispatch" else "transit_days", rng)
    return df


def pick_dims(kind, cur, rng):
    """Choose a random segment, or two that overlap, with enough orders in the week."""
    if kind == "broad":
        return {}, np.ones(len(cur), bool)
    names = rng.choice(DIMS.get(kind, ALL_DIMS), 2 if kind == "two_dimension" else 1, replace=False)
    if set(names) == {"seller_id", "seller_state"}:
        return None
    dims, mask = {}, np.ones(len(cur), bool)
    for d in names:
        counts = cur[d][mask].value_counts()
        counts = counts[(counts >= 12) & (counts.index != "unknown")]
        if counts.empty:
            return None
        dims[str(d)] = str(rng.choice(counts.index)); mask &= (cur[d] == dims[str(d)]).to_numpy()
    return dims, mask


def make(kind, orders, weeks, rng):
    """Draw random weeks and segments until the planted change is large enough to raise an alert."""
    for _ in range(20000):
        kinds = [kind]
        if kind == "two_causes":  # two separate problems that hit the same metric in the same week
            pool = [["volume_drop", "cancellations"], ["volume_spike", "volume_spike"], ["volume_drop", "volume_drop"],
                    ["slow_dispatch", "slow_transit"]]
            kinds = pool[rng.integers(len(pool))]
        metric = METRIC.get(kinds[0], "revenue")
        week = weeks[rng.integers(len(weeks))]
        try:
            real = analysis.detect(metric, week.isoformat())
        except ValueError:
            continue
        if abs(real["z"]) > 1:  # the real week must be calm, so the planted cause is the true cause
            continue
        cur = orders[orders.order_week == week].reset_index(drop=True)
        picks = [pick_dims(k, cur, rng) for k in kinds]
        if None in picks:
            continue
        if len(picks) == 2:
            (d1, m1), (d2, m2) = picks
            if d1 == d2 or (m1 & m2).sum() > 0.35 * min(m1.sum(), m2.sum()):
                continue
            if (m1 | m2).mean() > 0.6:  # that would be a broad change, not two local ones
                continue
            picks[1] = (d2, m2 & ~m1)  # an order is changed once
        new, impacts = cur, []
        size = lambda x, y: abs(y - x) / (x if metric == "revenue" else 1)
        for k, (d, m) in zip(kinds, picks):
            before = value(new, metric)
            part = plant(cur[m], k, np.ones(m.sum(), bool), rng)
            new = pd.concat([new[~new.index.isin(cur.index[m])], part.set_index(np.arange(len(part)) + 10 ** 6 * (len(impacts) + 1))])
            impacts.append(size(before, value(new, metric)))
        if min(impacts) < MIN_IMPACT[metric]:
            continue
        sd = abs(real["change"] / real["z"]) if real["z"] else float("inf")
        a, b = value(cur, metric), value(new, metric)
        if abs(b - real["baseline"]) / sd < 2:  # nobody investigates a week that raises no alert
            continue
        hist = orders[(orders.order_week < week) & (orders.order_week >= week - timedelta(weeks=8))]
        causes = [{"dims": d, "driver": DRIVER[k]} for k, (d, m) in zip(kinds, picks)]
        for c, k, (d, m) in zip(causes, kinds, picks):  # did this planted change push its driver up or down?
            seg = new[np.logical_and.reduce([new[x] == v for x, v in d.items()])] if d else new
            c["up"] = bool(k == "volume_spike" or k in ("cancellations", "slow_dispatch", "slow_transit", "late_reviews")
                           or (k == "order_value" and seg.order_value.mean() > cur[m].order_value.mean()))
        return pd.concat([hist, new]), {"kind": kind, "metric": metric, "week": week.isoformat(), "causes": causes,
                                        "metric_before": float(a), "metric_after": float(b)}
    raise RuntimeError(f"could not create a {kind} case")


def write(schema, df, notes, con):
    db.check_schema(schema)
    con.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE; CREATE SCHEMA {schema}; "
                f"CREATE TABLE {schema}.orders_fact (LIKE mart.orders_fact); CREATE TABLE {schema}.events (LIKE mart.events)")
    df = df.astype({"is_late": "Int64", "is_canceled": "Int64"})
    buf = io.StringIO(); df.to_csv(buf, index=False, header=False)
    with con.cursor().copy(f"COPY {schema}.orders_fact ({','.join(df.columns)}) FROM STDIN WITH (FORMAT csv)") as cp:
        cp.write(buf.getvalue())
    con.cursor().executemany(f"INSERT INTO {schema}.events VALUES (%(event_id)s, %(event_date)s, %(title)s, %(body)s, 'synthetic test note')", notes)
    db.grant_read(schema, con)


def main():
    p = argparse.ArgumentParser(); p.add_argument("--split", choices=SPLITS, default="test"); a = p.parse_args()
    per_kind, seed = SPLITS[a.split]
    rng = np.random.default_rng(seed)
    orders = db.read("SELECT * FROM orders_fact ORDER BY order_id")
    orders["is_late"] = orders["is_late"].astype(float)
    weeks = [date(2017, 5, 1) + timedelta(weeks=i) for i in range(68)]  # up to mid-August 2018
    truth = []
    with db.admin() as con:
        for i, kind in enumerate([k for k in KINDS for _ in range(per_kind)], 1):
            df, t = make(kind, orders, weeks, rng)
            t = {"id": f"case_{a.split}_{i:03d}", **t}
            notes = make_notes(t, orders, rng)  # also records the right event id for each cause
            write(t["id"], df, notes, con); truth.append(t)
            print(t["id"], kind, t["metric"], t["week"], [(c["dims"], c["driver"], c["event_id"]) for c in t["causes"]])
    (ROOT / "evals" / f"truth_{a.split}.json").write_text(json.dumps(truth, indent=1))


if __name__ == "__main__":
    main()
