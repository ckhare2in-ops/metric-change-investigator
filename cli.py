"""python cli.py revenue 2018-05-21        (add --model rules to run without an LLM)"""
import argparse, uuid
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from investigator.brain import make_brain, seg_name
from investigator.config import MODEL
from investigator.graph import build
from investigator.metrics import METRICS

p = argparse.ArgumentParser()
p.add_argument("metric", choices=METRICS); p.add_argument("week", help="a Monday, YYYY-MM-DD")
p.add_argument("--model", default=MODEL); p.add_argument("--yes", action="store_true", help="approve automatically")
a = p.parse_args()
brain = make_brain(a.model)
graph, cfg = build(brain, InMemorySaver()), {"configurable": {"thread_id": str(uuid.uuid4())}}
step = {"metric": a.metric, "week": a.week}
while True:
    for update in graph.stream(step, cfg, stream_mode="updates"):
        for node, out in update.items():
            if node == "plan":
                print(f"plan: {', '.join(out['plan'])} ({out['reasoning']})")
            elif node == "verify":
                print(f"verify: {len(out['verified'])} passed, {len(out['rejected'])} rejected")
            elif node == "choose":
                print("cause:", seg_name(out["causes"][-1]["dims"]) if out["more"] else "nothing more found")
            elif node == "check_rest" and out["more"]:
                print(f"the rest still moved {out['residual']['pct']:+.1f}%, looking for another cause")
    snap = graph.get_state(cfg)
    if not snap.next:
        break
    print("\n" + snap.interrupts[0].value["summary"] + "\n")
    ans = "y" if a.yes else input("Approve? [y] or type feedback to send it back: ").strip()
    step = Command(resume={"approved": ans.lower() in ("y", "yes"), "feedback": ans})
print("Report:", graph.get_state(cfg).values["report_path"])
if getattr(brain, "fallbacks", None):
    print("LLM problems, rules used instead:", *brain.fallbacks, sep="\n  ")
