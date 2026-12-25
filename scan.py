"""Check every metric and queue a report for each unusual change.

    python scan.py                       # latest complete week in the data
    python scan.py --week 2018-07-30
    python scan.py --since 2018-05-14    # replay several weeks, useful for a demo

Run it weekly with cron:  0 7 * * 1  cd /path/to/project && python scan.py
"""
import argparse
from investigator import db, inbox, report
from investigator.brain import make_brain
from investigator.config import MODEL
from investigator.graph import build

p = argparse.ArgumentParser()
p.add_argument("--week"); p.add_argument("--since"); p.add_argument("--model", default=MODEL)
a = p.parse_args()
# The export stops partway through the last weeks of 2018, so weeks with few orders are not complete.
weeks = [str(w) for w in db.read("""SELECT order_week FROM orders_fact GROUP BY 1 HAVING count(*) >= 500 ORDER BY 1""").order_week]
todo = [a.week] if a.week else [w for w in weeks if w >= a.since] if a.since else weeks[-1:]
brain = make_brain(a.model)
saver, pool = inbox.open_store()
graph, new = build(brain, saver), []
try:
    for w in todo:
        started = inbox.scan(graph, w)
        print(w, ", ".join(started) or "nothing new")
        new += started
finally:
    pool.close()
print(f"{len(new)} new, {len(inbox.rows())} waiting for approval. Open them with: streamlit run app.py")
if new:
    report.slack(f"{len(new)} metric changes were investigated and are waiting for approval.")
for f in getattr(brain, "fallbacks", []):
    print("LLM problem, rules used instead:", f)
