"""All arithmetic lives here. The LLM never computes a number.

For each segment we ask a counterfactual question: if this segment had moved like the rest of the
business, how much of the change in the metric would disappear? That fraction is `share`.
`z` says how unusual the segment's own deviation is compared with the baseline weeks.
"""
from datetime import date, timedelta
import numpy as np
import pandas as pd
from . import db
from .config import BASELINE_WEEKS
from .metrics import AGG_SQL, DIMENSIONS, METRICS

MIN_SHARE, MIN_Z, MIN_ORDERS = 0.35, 2.5, 8  # tuned on the dev cases only
STRONG_SHARE, STRONG_Z = 0.15, 5.0  # a smaller share is enough if the segment is wildly out of line
MAX_INNER = 0.85  # a slice holding nearly all of the segment adds nothing
AGG = ["placed", "canceled", "revenue", "late", "delivered", "dispatch_sum", "transit_sum", "promise_sum", "review_sum", "review_n"]


def fetch(week: str, dims: list[str], schema="mart", where: dict | None = None, exclude=()) -> pd.DataFrame:
    """Weekly aggregates. `exclude` lists segments to leave out, i.e. causes already found."""
    for d in [*dims, *(where or {}), *(d for x in exclude for d in x)]:
        if d not in DIMENSIONS:
            raise ValueError(f"unknown dimension {d}")
    wk = date.fromisoformat(week)
    sel = "".join(f", {d}" for d in dims)
    cond = "".join(f" AND {d} = %s" for d in (where or {}))
    cond += "".join(" AND NOT (" + " AND ".join(f"{d} = %s" for d in x) + ")" for x in exclude)
    return db.read(f"SELECT order_week{sel},{AGG_SQL} FROM orders_fact "
                   f"WHERE order_week BETWEEN %s AND %s{cond} GROUP BY order_week{sel}",
                   [wk - timedelta(weeks=BASELINE_WEEKS), wk, *(where or {}).values(),
                    *(v for x in exclude for v in x.values())], schema)


def _value(df, m):
    return df[m.num].sum() / (max(df[m.den].sum(), 1e-9) if m.den else 1)


def detect(metric: str, week: str, schema="mart", exclude=()) -> dict:
    """Compare the week with the previous eight."""
    m, df = METRICS[metric], fetch(week, [], schema, None, exclude)
    wk = date.fromisoformat(week)
    cur, base = df[df.order_week == wk], df[df.order_week < wk]
    if cur.empty or len(base) < 4:
        raise ValueError(f"not enough data around week {week}")
    weekly = base[m.num] / (base[m.den] if m.den else 1)
    current = _value(cur, m)
    baseline = float(weekly.mean()) if not m.den else _value(base, m)
    sd = max(float(weekly.std(ddof=1)), 0.01 * abs(baseline), 1e-9)
    return {"metric": metric, "week": week, "current": float(current), "baseline": float(baseline),
            "change": float(current - baseline), "pct": float((current - baseline) / baseline * 100),
            "z": float((current - baseline) / sd), "weeks": len(base)}


def _excess(N, D, t, base):
    """Per-segment excess movement in week t against `base` weeks, in units of the overall metric."""
    if D is None:
        b, c = N[base].mean(0), N[t]
        B, C = b.sum(), c.sum()
        rest = (C - c) / np.where(B - b > 1e-9, B - b, np.nan)
        return c - b * rest, C - B
    b, c, db_, dc = N[base].sum(0), N[t], D[base].sum(0), D[t]
    B, C, DB, DC = b.sum(), c.sum(), db_.sum(), dc.sum()
    overall = B / DB
    seg_rate = np.where(db_ > 0, b / np.where(db_ > 0, db_, 1), overall)
    rest_cur = (C - c) / np.where(DC - dc > 0, DC - dc, np.nan)
    rest_base = (B - b) / np.where(DB - db_ > 0, DB - db_, np.nan)
    return (c - dc * (seg_rate + rest_cur - rest_base)) / DC, C / DC - B / DB


def breakdown(metric: str, week: str, dim: str, schema="mart", where: dict | None = None, top=3, exclude=(), change=None) -> list[dict]:
    """Rank the segments of one dimension by how much of the metric change they explain.

    `change` is the size of the original alert, so that shares stay comparable once some causes are excluded.
    """
    m, wk = METRICS[metric], date.fromisoformat(week)
    df = fetch(week, [dim], schema, where, exclude)
    if df.empty or wk not in set(df.order_week):
        return []
    weeks = sorted(df.order_week.unique())
    cube = {c: df.pivot_table(index="order_week", columns=dim, values=c, aggfunc="sum", fill_value=0).reindex(weeks)
            for c in {m.num, m.den or m.num, "placed"}}
    segs = list(cube["placed"].columns)
    if len(segs) < 2 or len(weeks) < 5:
        return []
    N, D = cube[m.num].to_numpy(float), cube[m.den].to_numpy(float) if m.den else None
    t, base = len(weeks) - 1, np.arange(len(weeks) - 1)
    ex, total = _excess(N, D, t, base)
    total = change if change is not None else total
    hist = np.array([_excess(N, D, k, base[base != k])[0] for k in base])
    ref = abs(N[base].sum() / (D[base].sum() if D is not None else len(base)))
    sd = np.maximum(np.nan_to_num(np.nanstd(hist, axis=0, ddof=1)), 0.002 * max(ref, abs(total)) + 1e-12)
    placed = cube["placed"].to_numpy(float)
    big = np.maximum(placed[t], placed[base].mean(0)) >= MIN_ORDERS
    share = np.nan_to_num(np.where(big, ex / (total if abs(total) > 1e-12 else np.nan), 0))
    out = []
    for i in np.argsort(-share)[:top]:
        if share[i] <= 0.05:
            continue
        where_all = {**(where or {}), dim: segs[i]}
        out.append({"dims": where_all, "share": float(share[i]), "z": float(ex[i] / sd[i]),
                    "size": float(placed[base, i].sum() / placed[base].sum())})
    return out


def verify(f: dict) -> tuple[bool, str]:
    share, z = f["share"], abs(f["z"])
    if (share >= MIN_SHARE and z >= MIN_Z) or (share >= STRONG_SHARE and z >= STRONG_Z):
        return True, "explains a real part of the change, and the move is unusual for this segment"
    if share < MIN_SHARE:
        return False, f"explains only {share:.0%} of the change"
    return False, f"movement is within its normal weekly noise (z={f['z']:.1f})"


def profile(metric: str, week: str, dims: dict, schema="mart", exclude=()) -> dict:
    """Before/after numbers and the most likely driver for one segment."""
    df = fetch(week, [], schema, dims, exclude)
    rest = fetch(week, [], schema)
    wk = date.fromisoformat(week)

    def stats(x, weeks):
        s = x[AGG].sum()
        d = lambda a, b: float(s[a] / s[b]) if s[b] else 0.0
        return {"orders": float(s.placed / weeks), "revenue": float(s.revenue / weeks),
                "order_value": float(s.revenue / max(s.placed - s.canceled, 1)), "cancel_rate": d("canceled", "placed"),
                "late_rate": d("late", "delivered"), "dispatch_days": d("dispatch_sum", "delivered"),
                "transit_days": d("transit_sum", "delivered"),
                "promise_days": d("promise_sum", "delivered"), "avg_review": d("review_sum", "review_n")}
    n = rest[rest.order_week < wk].order_week.nunique()
    b, c = stats(df[df.order_week < wk], n), stats(df[df.order_week == wk], 1)
    if metric == "revenue":
        lr = lambda x, y: float(np.log(max(x, 1e-6) / max(y, 1e-6)))
        eff = {"order_volume": lr(c["orders"], b["orders"]), "order_value": lr(c["order_value"], b["order_value"]),
               "cancellations": lr(1 - c["cancel_rate"], 1 - b["cancel_rate"])}
        sign = 1 if c["revenue"] >= b["revenue"] else -1
        if min(b["orders"], c["orders"]) < 1:  # segment appeared or vanished
            eff = {"order_volume": float(sign)}
    elif metric == "late_rate":
        eff = {"seller_dispatch": c["dispatch_days"] - b["dispatch_days"],
               "carrier_transit": c["transit_days"] - b["transit_days"],
               "shorter_promise": b["promise_days"] - c["promise_days"]}
        sign = 1 if c["late_rate"] >= b["late_rate"] else -1
    else:
        sign = 1 if c["avg_review"] >= b["avg_review"] else -1
        # Olist-wide, a late order scores roughly two stars lower than an on-time one.
        by_late = -2.0 * (c["late_rate"] - b["late_rate"])
        eff = {"late_delivery": by_late, "order_experience": (c["avg_review"] - b["avg_review"]) - by_late}
    return {"baseline": b, "current": c, "driver": max(eff, key=lambda k: sign * eff[k])}


def _orders(week, dims, schema, exclude):
    return fetch(week, [], schema, dims, exclude).placed.sum()


def narrow(metric, week, f, schema="mart", exclude=()) -> dict | None:
    """Is the real cause a slice inside this segment (say, one category in one state)?"""
    best = None
    for d in DIMENSIONS:
        if d in f["dims"]:
            continue
        for s in breakdown(metric, week, d, schema, f["dims"], 1, exclude):
            if s["share"] >= 0.75 and abs(s["z"]) >= MIN_Z and s["size"] <= MAX_INNER:
                cand = {**s, "share": min(s["share"], 1.0) * f["share"], "size": s["size"] * f["size"]}
                for k, v in cand["dims"].items():  # e.g. seller X always ships from state Y: keep just the seller
                    if _orders(week, {k: v}, schema, exclude) <= 1.2 * _orders(week, cand["dims"], schema, exclude):
                        cand["dims"] = {k: v}
                        break
                if best is None or cand["share"] > best["share"]:
                    best = cand
    return best


def pick(verified: list[dict]) -> dict | None:
    """Among findings that explain a similar amount, prefer the smallest (most specific) segment."""
    if not verified:
        return None
    top = max(min(f["share"], 1.0) for f in verified)
    return min((f for f in verified if min(f["share"], 1.0) >= 0.75 * top), key=lambda f: f["size"])


def residual(metric, week, alert, causes, schema="mart") -> dict:
    """Leave out the causes found so far. Does any other segment still stand out?"""
    out = [c["dims"] for c in causes]
    try:
        d = detect(metric, week, schema, out)
    except ValueError:  # nothing left
        return {"abnormal": False, "pct": 0.0, "z": 0.0}
    left = any(verify(f)[0] for dim in DIMENSIONS
               for f in breakdown(metric, week, dim, schema, exclude=out, change=alert["change"]))
    return {"abnormal": left, "pct": d["pct"], "z": d["z"]}


def attribute(metric, week, causes, schema="mart") -> list[float]:
    """Share of the total change due to each cause, measured against the untouched part of the business."""
    m, wk = METRICS[metric], date.fromisoformat(week)

    def split(df):
        den = m.den or "placed"
        b, c = df[df.order_week < wk], df[df.order_week == wk]
        return b[m.num].sum(), c[m.num].sum(), b[den].sum(), c[den].sum()
    whole = fetch(week, [], schema)
    n = whole[whole.order_week < wk].order_week.nunique()
    B, C, DB, DC = split(whole)
    rb, rc, rdb, rdc = split(fetch(week, [], schema, None, [c["dims"] for c in causes]))
    out = []
    for i, cause in enumerate(causes):
        b, c, db_, dc = split(fetch(week, [], schema, cause["dims"], [x["dims"] for x in causes[:i]]))
        if m.den:
            rest = (rc / rdc if rdc else C / DC) - (rb / rdb if rdb else B / DB)
            ex, total = (c - dc * ((b / db_ if db_ else B / DB) + rest)) / DC, C / DC - B / DB
        else:
            ex, total = c - b / n * (rc / (rb / n) if rb else 1), C - B / n
        out.append(float(ex / total) if abs(total) > 1e-12 else 0.0)
    return out
