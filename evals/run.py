"""Score an approach on the planted anomalies.

    python evals/run.py --approach rules                  # no LLM
    python evals/run.py --approach agent  --model groq:openai/gpt-oss-120b
    python evals/run.py --approach single_prompt --model groq:openai/gpt-oss-120b

Results are saved after each case, so an interrupted run (for example by a rate limit) resumes where it stopped.
"""
import argparse, json, os, re, sys, time
from pathlib import Path
from langchain_core.callbacks import get_usage_metadata_callback
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, Field
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from investigator import analysis, db
from investigator.brain import EVENT_RULES, LLMBrain, RulesBrain, alert_text, make_brain, seg_name
from investigator.config import MODEL
from investigator.graph import build
from investigator.metrics import DIMENSIONS, METRICS


class OneCause(BaseModel):
    dimension: str = Field(description="customer_state, seller_state, seller_id, category or payment_type")
    value: str
    second_dimension: str = Field(default="none", description="only if the cause is the overlap of two segments")
    second_value: str = "none"
    driver: str
    event_id: str = Field(default="none", description="id of the event behind this cause, or none")


class Diagnosis(BaseModel):
    causes: list[OneCause] = Field(description="empty if the change is broad-based; otherwise one entry per separate cause")
    broad_event_id: str = Field(default="none", description="only for a broad change: id of the event behind it, or none")


def single_prompt(case, llm):
    """Baseline: one call that sees the biggest movers of every dimension and all event notes of the period."""
    a = analysis.detect(case["metric"], case["week"], case["id"])
    m, tables = METRICS[case["metric"]], []
    for d in DIMENSIONS:
        df = analysis.fetch(case["week"], [d], case["id"])
        cur = df.order_week == max(df.order_week)
        c, b = df[cur].groupby(d)[analysis.AGG].sum(), df[~cur].groupby(d)[analysis.AGG].sum() / a["weeks"]
        idx = (c[m.num].sub(b[m.num], fill_value=0)).abs().sort_values(ascending=False).index[:8]
        t = b.reindex(idx).fillna(0).round(1).add_suffix("_base").join(c.reindex(idx).fillna(0).round(1).add_suffix("_now"))
        keep = ["placed", "canceled", m.num, *([m.den] if m.den else [])]
        if case["metric"] != "revenue":
            keep += ["late", "delivered", "dispatch_sum", "transit_sum", "promise_sum"]
        tables.append(f"By {d}:\n" + t[[f"{k}{s}" for k in dict.fromkeys(keep) for s in ("_base", "_now")]].to_csv())
    notes = db.read("SELECT event_id, event_date::text, title, body FROM events ORDER BY event_id", schema=case["id"])
    r = LLMBrain(llm).ask(Diagnosis, f"{alert_text(a)}\nDrivers: {m.drivers}\n"
                          "_base columns are averages per normal week, _now is this week.\n\n" + "\n".join(tables) +
                          "\nEvent notes:\n" + "\n".join(" | ".join(x) for x in notes.itertuples(index=False)) +
                          f"\n\nWhat caused the change? For events: {EVENT_RULES}")
    none = lambda x: None if x.strip().lower() in ("none", "") else x.strip()
    out = [{"dims": {k: v for k, v in ((c.dimension, c.value), (c.second_dimension, c.second_value)) if k in DIMENSIONS},
            "driver": c.driver, "event_id": none(c.event_id)} for c in r.causes]
    out = [c for c in out if c["dims"]]
    return out or [{"dims": {}, "driver": "broad_based", "event_id": none(r.broad_event_id)}], []


def agent(case, brain):
    graph = build(brain, InMemorySaver())
    s = graph.invoke({"metric": case["metric"], "week": case["week"], "schema": case["id"]},
                     {"configurable": {"thread_id": case["id"]}, "recursion_limit": 60})
    causes = s["causes"] or [s["broad"]]
    return [{"dims": c["dims"], "driver": c["driver"], "event_id": (c["event"] or {}).get("event_id"),
             "events_seen": c["events_seen"]} for c in causes], list(getattr(brain, "fallbacks", []))


def score(truth, got):
    seg = lambda cs: {tuple(sorted(c["dims"].items())) for c in cs}
    full = lambda cs: {(tuple(sorted(c["dims"].items())), c["driver"]) for c in cs}
    ev = lambda cs: {c["event_id"] for c in cs} - {None}
    return {"segment_ok": seg(truth) == seg(got), "full_ok": full(truth) == full(got),
            "causes_true": len(truth), "causes_named": len(got), "causes_right": len(full(truth) & full(got)),
            "events_ok": ev(truth) == ev(got), "wrong_links": len(ev(got) - ev(truth)),
            "all_ok": full(truth) == full(got) and ev(truth) == ev(got)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--approach", choices=["rules", "agent", "single_prompt"], default="rules")
    p.add_argument("--model", default=MODEL); p.add_argument("--split", default="test"); p.add_argument("--limit", type=int)
    p.add_argument("--pause", type=float, default=0, help="seconds between cases, for low rate limits")
    a = p.parse_args()
    if a.approach != "rules" and a.model == "rules":
        p.error("this approach needs an LLM: pass --model or set MODEL in .env")
    model = "rules" if a.approach == "rules" else a.model
    cases = json.loads((ROOT / "evals" / f"truth_{a.split}.json").read_text(encoding="utf-8"))[:a.limit]
    out = ROOT / "evals" / "results" / f"{a.split}_{a.approach}_{re.sub(r'[^a-zA-Z0-9.-]+', '-', model)}.json"
    out.parent.mkdir(exist_ok=True)
    # Rules runs are instant, so always start fresh; LLM runs resume.
    done = {} if model == "rules" or not out.exists() else {r["id"]: r for r in json.loads(out.read_text(encoding="utf-8"))}
    llm = None if model == "rules" else make_brain(model).llm
    for c in cases:
        if c["id"] in done:
            continue
        t0 = time.time()
        with get_usage_metadata_callback() as usage:
            if a.approach == "single_prompt":
                got, fb = single_prompt(c, llm)
            else:
                got, fb = agent(c, RulesBrain() if llm is None else LLMBrain(llm, model))
        tok = usage.usage_metadata.values()
        done[c["id"]] = {"id": c["id"], "kind": c["kind"], "truth": c["causes"], "answer": got, **score(c["causes"], got),
                         "seconds": round(time.time() - t0, 2), "input_tokens": sum(u["input_tokens"] for u in tok),
                         "output_tokens": sum(u["output_tokens"] for u in tok), "fallbacks": fb}
        out.write_text(json.dumps(list(done.values()), indent=1))
        r = done[c["id"]]
        show = lambda cs: "; ".join(f"{seg_name(x['dims'])} {x['driver']} {x['event_id']}" for x in cs)
        print("ok  " if r["all_ok"] else "MISS", c["id"], c["kind"], "| truth", show(c["causes"]), "| got", show(got), flush=True)
        if llm is not None:
            time.sleep(a.pause)
    rs, n = [done[c["id"]] for c in cases], len(cases)
    print(f"\n{a.approach} / {model} on {n} {a.split} cases")
    total = lambda k: sum(r[k] for r in rs)
    print(f"causes right (segment and driver): {total('full_ok')}/{n} ({total('full_ok') / n:.0%})")
    print(f"  of all planted causes, found:    {total('causes_right')}/{total('causes_true')}; wrong ones named: {total('causes_named') - total('causes_right')}")
    print(f"event link right:                  {total('events_ok')}/{n} ({total('events_ok') / n:.0%}); wrong links: {total('wrong_links')}")
    floor = sum(all(t["event_id"] is None for t in r["truth"]) for r in rs)
    print(f"  (never linking any event scores  {floor}/{n}, so that is the bar to beat)")
    print(f"everything right:                  {total('all_ok')}/{n} ({total('all_ok') / n:.0%})")
    for k in dict.fromkeys(r["kind"] for r in rs):
        g = [r for r in rs if r["kind"] == k]
        print(f"  {k:15s} causes {sum(r['full_ok'] for r in g)}/{len(g)}  events {sum(r['events_ok'] for r in g)}/{len(g)}")
    seen = [(t["event_id"], x["events_seen"]) for r in rs for t in r["truth"] for x in r["answer"]
            if t["event_id"] and t["dims"] == x["dims"] and "events_seen" in x]
    if seen:
        print(f"search returned the true event:    {sum(e in s for e, s in seen)}/{len(seen)}")
    print(f"seconds per case: {sum(r['seconds'] for r in rs) / n:.1f}")
    if llm is not None:
        i, o = sum(r["input_tokens"] for r in rs) / n, sum(r["output_tokens"] for r in rs) / n
        pi, po = (float(os.getenv(k) or 0) for k in ("PRICE_IN_PER_M", "PRICE_OUT_PER_M"))
        print(f"tokens per case: {i:.0f} in, {o:.0f} out" + (f"; cost ${(i * pi + o * po) / 1e6:.5f}" if pi else ""))
        print(f"cases where rules replaced a failed LLM step: {sum(bool(r['fallbacks']) for r in rs)}")


if __name__ == "__main__":
    main()
