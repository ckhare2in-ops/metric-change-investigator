"""Build docs/index.html: a static demo with real saved investigations. No server, database or API key needed to view it.

    python scripts/export_demo.py [--model groq:openai/gpt-oss-120b]
"""
import argparse, json, sys, time
from pathlib import Path
from langgraph.checkpoint.memory import InMemorySaver
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from evals.run import score
from investigator import db, inbox
from investigator.brain import make_brain, seg_name
from investigator.config import MODEL
from investigator.events import describe
from investigator.graph import build
from investigator.metrics import METRICS

TEST_CASES = ["case_test_060", "case_test_046", "case_test_001", "case_test_059"]  # two causes, broad, single cause, two causes
KEYS = ["orders", "revenue", "order_value", "cancel_rate", "late_rate", "dispatch_days", "transit_days", "promise_days", "avg_review"]


def investigate(model, metric, week, schema="mart"):
    brain, trace = make_brain(model), []
    graph, cfg = build(brain, InMemorySaver()), inbox.config("demo")
    for upd in graph.stream({"metric": metric, "week": week, "schema": schema}, cfg, stream_mode="updates"):
        for node, out in upd.items():
            if node == "detect":
                trace.append(["Detect", f"{out['alert']['pct']:+.0f}% against the previous eight weeks (z = {out['alert']['z']:.1f})"])
            elif node == "plan":
                trace.append(["Plan", "Test " + ", ".join(d.replace("_", " ") for d in out["plan"])])
            elif node == "verify":
                trace.append(["Verify", f"{len(out['verified'])} explanations hold up, {len(out['rejected'])} ruled out"])
            elif node == "explore" and out["queries"]:
                trace.append(["Query", "; ".join(q["purpose"] for q in out["queries"])])
            elif node == "choose":
                trace.append(["Choose", "Cause: " + describe(out["causes"][-1]["dims"]) if out["more"] else "No further cause"])
            elif node == "check_rest" and out["more"]:
                trace.append(["Look again", "Another segment still stands out"])
            elif node == "match_events":
                hits = [c["event"]["title"] for c in out["causes"] or [out["broad"]] if c["event"]]
                trace.append(["Match events", "Linked: " + "; ".join(hits) if hits else "No matching event"])
            elif node == "check":
                trace.append(["Check numbers", "Invented number found, rewriting" if out["problem"] else "Every number is in the evidence"])
    trace.append(["Wait", "Paused until a person approves"])
    s = graph.get_state(cfg).values
    if getattr(brain, "fallbacks", None):
        print("  LLM problems:", brain.fallbacks)
    ev = lambda c: c["event"] and {k: c["event"][k] for k in ("event_id", "event_date", "title", "body", "source")}
    causes = [{"name": describe(c["dims"]), "dims": c["dims"], "driver": c["driver"], "driver_text": METRICS[metric].drivers[c["driver"]],
               "share": round(c["contribution"], 3), "event": ev(c), "reason": c["event_reason"],
               "before": {k: round(c["profile"]["baseline"][k], 4) for k in KEYS}, "after": {k: round(c["profile"]["current"][k], 4) for k in KEYS}}
              for c in s["causes"]]
    a = s["alert"]
    return {"metric": metric, "week": week, "current": a["current"], "baseline": a["baseline"], "pct": a["pct"], "z": a["z"], "causes": causes,
            "broad_event": None if s["causes"] else ev(s["broad"]), "ruled_out": s["ruled_out"], "trace": trace}


def main():
    p = argparse.ArgumentParser(); p.add_argument("--model", default=MODEL)
    p.add_argument("--repo", default="", help="link to your GitHub repository"); p.add_argument("--pause", type=float, default=0)
    a = p.parse_args()
    weekly = db.read("""SELECT order_week::text AS week, sum(order_value) FILTER (WHERE is_canceled=0) AS revenue, avg(is_late)::float8 AS late_rate,
                        avg(review_score)::float8 AS avg_review FROM orders_fact WHERE order_week BETWEEN '2017-07-03' AND '2018-08-13'
                        GROUP BY 1 ORDER BY 1""").round(4)
    real = []
    for w in weekly.week:
        for al in inbox.alerts(w):
            print(al["metric"], w); real.append(investigate(a.model, al["metric"], w)); time.sleep(a.pause)
    tests = []
    truth = {t["id"]: t for t in json.loads((ROOT / "evals" / "truth_test.json").read_text(encoding="utf-8"))}
    for cid in TEST_CASES:
        t = truth[cid]; r = investigate(a.model, t["metric"], t["week"], cid); time.sleep(a.pause)
        got = [{"dims": c["dims"], "driver": c["driver"], "event_id": (c["event"] or {}).get("event_id")} for c in r["causes"]] or \
              [{"dims": {}, "driver": "broad_based", "event_id": (r["broad_event"] or {}).get("event_id")}]
        notes = db.read("SELECT event_id, event_date::text AS event_date, title, body FROM events ORDER BY event_id", schema=cid).to_dict("records")
        tests.append({**r, "id": cid, "score": score(t["causes"], got), "got": [{**g, "name": describe(g["dims"])} for g in got], "notes": notes,
                      "truth": [{"name": describe(c["dims"]), "driver": c["driver"], "event_id": c["event_id"]} for c in t["causes"]]})
    board = []
    for f in sorted((ROOT / "evals" / "results").glob("test_*.json")):
        rs = json.loads(f.read_text(encoding="utf-8"))
        if len(rs) != len(truth):
            continue  # unfinished run
        kind = f.stem.split("_", 1)[1]
        board.append({"name": "Rules only" if kind.startswith("rules") else "LangGraph agent" if kind.startswith("agent") else "Single LLM prompt",
                      "n": len(rs), "causes": sum(r["full_ok"] for r in rs), "events": sum(r["events_ok"] for r in rs),
                      "wrong_links": sum(r["wrong_links"] for r in rs)})
    data = {"weekly": weekly.to_dict("records"), "real": real, "tests": tests, "board": board, "floor": sum(all(c["event_id"] is None for c in t["causes"]) for t in truth.values()), "repo": a.repo,
            "engine": "rules" if a.model == "rules" else a.model.split(":")[-1]}
    html = (ROOT / "docs" / "template.html").read_text(encoding="utf-8")
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    (ROOT / "docs" / "index.html").write_text(html.replace("/*DATA*/null", blob), encoding="utf-8")
    print(f"docs/index.html written: {len(real)} real investigations, {len(tests)} test cases")


if __name__ == "__main__":
    main()
