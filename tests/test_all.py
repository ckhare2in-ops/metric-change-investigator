"""Needs the database (scripts/setup_db.py). No API key: a scripted model stands in for the LLM."""
import sys
from pathlib import Path
import psycopg, pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from evals.run import score
from investigator import analysis, db, events, inbox, report
from investigator.brain import Choice, EventMatch, LLMBrain, NextStep, Plan, Report, RulesBrain, unsupported_numbers
from investigator.graph import build
from investigator.report import to_markdown
from investigator.guard import UnsafeSQL, check_sql

SELLER = "53243585a1d6dc2643021fd1853d8905"
ALERT = {"metric": "revenue", "week": "2017-08-28"}  # a real spike caused by one new seller
CFG = {"configurable": {"thread_id": "t"}}


@pytest.fixture(autouse=True)
def tmp_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "OUT", tmp_path); monkeypatch.setattr(report, "SLACK_WEBHOOK_URL", "")


class ScriptedLLM:
    """Returns queued answers per schema and records the prompts."""
    def __init__(self, **answers):
        self.answers, self.prompts = {k: list(v) for k, v in answers.items()}, []

    def with_structured_output(self, schema):
        outer = self
        class R:
            def invoke(self, msgs):
                outer.prompts.append((schema.__name__, msgs[-1][1]))
                q = outer.answers[schema.__name__]
                a = q.pop(0) if len(q) > 1 else q[0]
                if isinstance(a, Exception):
                    raise a
                return a
        return R()


def P(*d): return Plan(dimensions=list(d), reasoning="r")
DONE = NextStep(action="done", purpose="clear")


@pytest.mark.parametrize("sql", [
    "DELETE FROM orders_fact", "SELECT 1; DROP TABLE orders_fact", "SELECT * FROM mart.orders_fact",
    "SELECT * FROM raw.orders", "SELECT * FROM pg_roles", "SELECT pg_sleep(60) FROM orders_fact",
    "SELECT * INTO x FROM orders_fact", "SELECT set_config('search_path','raw',false) FROM orders_fact",
    "WITH d AS (DELETE FROM orders_fact RETURNING *) SELECT * FROM d", "SELECT pg_read_file('/etc/passwd')", "not sql"])
def test_guard_blocks(sql):
    with pytest.raises(UnsafeSQL):
        check_sql(sql)


def test_guard_allows_normal_analysis():
    q = """WITH x AS (SELECT date_trunc('month', order_week) m, category, sum(order_value) FILTER (WHERE is_canceled=0) r
           FROM orders_fact WHERE order_week >= DATE '2018-01-01' GROUP BY 1,2)
           SELECT m, category, r, CASE WHEN r > 100 THEN 'big' ELSE 'small' END AS s FROM x ORDER BY r DESC NULLS LAST"""
    assert len(db.read(check_sql(q))) == 20


def test_database_role_cannot_write_or_read_raw():
    for q in ("UPDATE orders_fact SET is_late = 0", "SELECT * FROM raw.orders LIMIT 1"):
        with pytest.raises(psycopg.Error):
            db.read(q)
    with pytest.raises(psycopg.Error):
        db.read("SET default_transaction_read_only = off; DELETE FROM orders_fact")


def test_number_check():
    ev = "revenue 181,636 vs 116,197 (+56.3%, z=8.3) for week 2017-08-28"
    assert unsupported_numbers("Revenue hit R$ 181,636, up 56%.", ev) == []
    assert unsupported_numbers("Revenue rose 71%.", ev) == ["71"]


def test_rules_find_new_seller_and_wait_for_approval():
    g = build(RulesBrain(), InMemorySaver())
    s = g.invoke(ALERT, CFG)
    assert [c["dims"] for c in s["causes"]] == [{"seller_id": SELLER}] and s["causes"][0]["driver"] == "order_volume"
    assert g.get_state(CFG).next == ("review",) and "report_path" not in s
    s = g.invoke(Command(resume={"approved": True}), CFG)
    assert Path(s["report_path"]).read_text(encoding="utf-8").startswith("# Weekly revenue")


def test_black_friday_is_broad_based_and_linked():
    s = build(RulesBrain(), InMemorySaver()).invoke({"metric": "revenue", "week": "2017-11-20"}, CFG)
    assert s["causes"] == [] and s["broad"]["event"]["title"] == "Black Friday"
    assert "Black Friday" in to_markdown(s)


def test_event_window_looks_ahead_only_for_delivery_metrics():
    broad = {"dims": {}, "driver": "broad_based"}
    ids = lambda metric: {e["event_id"] for e in events.search(broad, metric, "2018-05-14")}
    assert "PUB-04" in ids("late_rate") and "PUB-04" not in ids("revenue")  # truck strike began on 21 May


def test_attribution_is_about_the_whole_change():
    c = [{"dims": {"seller_id": SELLER}}]
    assert 0.7 < analysis.attribute("revenue", "2017-08-28", c)[0] < 1


def scripted(**over):
    base = dict(Plan=[P("customer_state"), P("seller_id"), P("seller_id", "category")],   # first guess finds nothing -> loops back
                NextStep=[DONE], Choice=[Choice(candidate=1, driver="order_volume")],
                EventMatch=[EventMatch(event_id="none", reason="nothing fits")], Report=[Report(summary="One new seller caused it.")])
    return ScriptedLLM(**{**base, **over})


def test_llm_path_loop_number_check_and_feedback():
    llm = scripted(Report=[Report(summary="Up 99.9% because of one seller."), Report(summary="One new seller caused it.")])  # first one invents a number
    g = build(LLMBrain(llm), InMemorySaver())
    s = g.invoke(ALERT, CFG)
    assert [c["dims"] for c in s["causes"]] == [{"seller_id": SELLER}]
    assert s["summary"] == "One new seller caused it." and s["attempts"] == 2
    assert any("99.9" in p for n, p in llm.prompts if n == "Report")
    g.invoke(Command(resume={"approved": False, "feedback": "check the category too"}), CFG)
    assert any("check the category too" in p for n, p in llm.prompts if n == "Plan")
    s = g.invoke(Command(resume={"approved": True}), CFG)
    assert s["status"] == "published" and s["revision"] == 1


def test_llm_sql_is_checked_and_retried():
    llm = scripted(NextStep=[NextStep(action="query", purpose="bad", sql="SELECT * FROM raw.orders"),
                             NextStep(action="query", purpose="start", sql=f"SELECT min(order_week) FROM orders_fact WHERE seller_id='{SELLER}'"), DONE])
    f = {"dims": {"seller_id": SELLER}, "share": .8, "z": 9, "size": .1, "profile": analysis.profile("revenue", "2017-08-28", {"seller_id": SELLER})}
    state = {"alert": analysis.detect("revenue", "2017-08-28"), "causes": [], "verified": [f, f], "schema": "mart"}
    done = LLMBrain(llm).explore(state)
    assert [q["purpose"] for q in done] == ["start"] and any("not allowed" in p for _, p in llm.prompts)


def test_llm_cannot_link_an_event_that_was_not_found():
    b = LLMBrain(scripted(EventMatch=[EventMatch(event_id="PUB-99", reason="made up")]))
    s = build(b, InMemorySaver()).invoke({"metric": "revenue", "week": "2017-11-20"}, CFG)
    assert s["broad"]["event"] is None and b.fallbacks[0].startswith("match_event")


def test_llm_outage_falls_back_and_is_recorded():
    boom = [RuntimeError("503")]
    b = LLMBrain(ScriptedLLM(Plan=boom, NextStep=boom, Choice=boom, EventMatch=boom, Report=boom))
    s = build(b, InMemorySaver()).invoke(ALERT, CFG)
    assert s["causes"][0]["dims"] == {"seller_id": SELLER}
    assert {f.split(":")[0] for f in b.fallbacks} >= {"plan", "choose", "write"}


def test_scan_queues_once_and_approval_survives_restart():
    saver, pool = inbox.open_store()
    thread = "scan-revenue-2017-08-28"
    try:
        with db.admin() as con:
            con.execute("DELETE FROM app.investigations WHERE thread_id = %s", (thread,)); saver.delete_thread(thread)
        assert inbox.scan(build(RulesBrain(), saver), "2017-08-28") == [thread]
        assert inbox.scan(build(RulesBrain(), saver), "2017-08-28") == []
    finally:
        pool.close()
    saver, pool = inbox.open_store()  # a new process
    try:
        g = build(RulesBrain(), saver)
        g.invoke(inbox.answer(True), inbox.config(thread))
        assert inbox.sync(g, thread) == "published"
    finally:
        pool.close()


def test_scoring():
    a, b = {"dims": {"x": "1"}, "driver": "d", "event_id": "E1"}, {"dims": {"y": "2"}, "driver": "d", "event_id": None}
    assert score([a, b], [b, a])["all_ok"]
    r = score([a, b], [{**a, "event_id": "E9"}])
    assert not r["full_ok"] and r["causes_right"] == 1 and r["wrong_links"] == 1


def test_detect_rejects_missing_week():
    with pytest.raises(ValueError):
        analysis.detect("revenue", "2030-01-07")
