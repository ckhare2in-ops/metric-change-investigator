"""Approval queue. Paused investigations live in Postgres; this table is the list of them."""
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from . import analysis, db
from .config import ADMIN_URL
from .metrics import METRICS

ALERT_Z, ALERT_PCT = 2.5, 10


def open_store():
    """Create the queue table and the checkpointer that lets a paused run survive a restart."""
    with db.admin() as con:
        con.execute("""CREATE SCHEMA IF NOT EXISTS app;
            CREATE TABLE IF NOT EXISTS app.investigations (
              thread_id text PRIMARY KEY, metric text NOT NULL, week date NOT NULL, pct float8, z float8, summary text,
              status text NOT NULL, source text NOT NULL, created_at timestamptz NOT NULL DEFAULT now())""")
    pool = ConnectionPool(ADMIN_URL, kwargs={"autocommit": True, "row_factory": dict_row}, open=True)
    saver = PostgresSaver(pool)
    saver.setup()
    return saver, pool


def rows(status="waiting"):
    with db.admin(row_factory=dict_row) as con:
        return con.execute("SELECT * FROM app.investigations WHERE status = %s ORDER BY abs(z) DESC", (status,)).fetchall()


def config(thread_id):
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}


def sync(graph, thread_id, source="manual"):
    """Copy the state of a run into the queue."""
    s = graph.get_state(config(thread_id))
    v = s.values
    status = "waiting" if s.next == ("review",) else v.get("status", "failed") if not s.next else "failed"
    with db.admin() as con:
        con.execute("""INSERT INTO app.investigations (thread_id, metric, week, pct, z, summary, status, source)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (thread_id) DO UPDATE
                       SET summary = excluded.summary, status = excluded.status""",
                    (thread_id, v["metric"], v["week"], v["alert"]["pct"], v["alert"]["z"], v.get("summary"), status, source))
    return status


def answer(approved: bool, feedback=""):
    return Command(resume={"approved": approved, "feedback": feedback})


def alerts(week: str, schema="mart") -> list[dict]:
    """Metrics that moved unusually in this week."""
    out = []
    for m in METRICS:
        try:
            a = analysis.detect(m, week, schema)
        except ValueError:
            continue
        # A review average moves in tenths of a star, so a 10% rule would silence it.
        if abs(a["z"]) >= ALERT_Z and (m == "avg_review" or abs(a["pct"]) >= ALERT_PCT):
            out.append(a)
    return out


def scan(graph, week: str) -> list[str]:
    """Investigate every alert of the week once and leave the reports waiting for approval."""
    started = []
    with db.admin() as con:
        known = {r[0] for r in con.execute("SELECT thread_id FROM app.investigations WHERE status <> 'failed'")}
    for a in alerts(week):
        thread = f"scan-{a['metric']}-{week}"
        if thread in known:
            continue
        graph.invoke({"metric": a["metric"], "week": week}, config(thread))
        sync(graph, thread, "scan")
        started.append(thread)
    return started
