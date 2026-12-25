"""streamlit run app.py : approve queued reports or start an investigation."""
import uuid
from datetime import date
import altair as alt
import streamlit as st
from investigator import db, inbox, report
from investigator.brain import make_brain, seg_name
from investigator.config import MODEL
from investigator.graph import build
from investigator.metrics import METRICS

st.set_page_config(page_title="Metric Change Investigator", layout="wide")


@st.cache_resource
def store():
    return inbox.open_store()[0]


@st.cache_data
def weekly():
    return db.read("""SELECT order_week, sum(order_value) FILTER (WHERE is_canceled=0) AS revenue,
                      avg(is_late)::float8 AS late_rate, avg(review_score)::float8 AS avg_review
                      FROM orders_fact WHERE order_week BETWEEN '2017-03-06' AND '2018-08-20' GROUP BY 1 ORDER BY 1""")


brain = make_brain(MODEL)
graph = build(brain, store())


def run(step, thread, source="manual"):
    with st.status("Investigating", expanded=True) as box:
        for upd in graph.stream(step, inbox.config(thread), stream_mode="updates"):
            for node, out in upd.items():
                if node == "plan":
                    st.write(f"Testing {', '.join(out['plan'])}: {out['reasoning']}")
                elif node == "verify":
                    st.write(f"{len(out['verified'])} explanations passed verification, {len(out['rejected'])} ruled out")
                elif node == "explore" and out["queries"]:
                    st.write(f"Ran {len(out['queries'])} follow-up queries")
                elif node == "choose" and out["more"]:
                    st.write(f"Cause found: {seg_name(out['causes'][-1]['dims'])}")
                elif node == "check_rest" and out["more"]:
                    st.write("Another segment still stands out, so the search continues")
        box.update(label="Investigation finished", state="complete", expanded=False)
    inbox.sync(graph, thread, source)
    if getattr(brain, "fallbacks", None):
        st.warning("The LLM failed on some steps, so rules were used: " + "; ".join(brain.fallbacks))


def show(thread):
    s = graph.get_state(inbox.config(thread))
    if not s.values:
        st.info("This investigation no longer exists."); return
    st.markdown(report.to_markdown(s.values).replace("R$", "R\\$"))
    if s.next == ("review",):
        fb = st.text_input("Feedback, if you are sending it back", key=f"fb-{thread}")
        a, b, _ = st.columns([1, 1, 3])
        if a.button("Approve and publish", type="primary", key=f"ok-{thread}"):
            run(inbox.answer(True), thread); st.rerun()
        if b.button("Send back", disabled=not fb, key=f"no-{thread}"):
            run(inbox.answer(False, fb), thread); st.rerun()
    elif s.values.get("status") == "published":
        st.success("Published: " + s.values["report_path"])


st.title("Why did this metric change?")
st.caption(f"Olist marketplace orders. Decision maker: {'rules only (no LLM configured)' if MODEL == 'rules' else MODEL}")
waiting = inbox.rows()
queue, new = st.tabs([f"Waiting for approval ({len(waiting)})", "Investigate a week"])

with queue:
    if waiting:
        names = {r["thread_id"]: f"{METRICS[r['metric']].label}, week of {r['week']} ({r['pct']:+.0f}%)" for r in waiting}
        show(st.selectbox("Report", list(names), format_func=names.get, key="queued"))
    else:
        st.info("Nothing is waiting. Run `python scan.py` to check the latest week, or investigate a week yourself.")

with new:
    data = weekly()
    c1, c2 = st.columns(2)
    metric = c1.selectbox("Metric", list(METRICS), index=1, format_func=lambda k: METRICS[k].label)
    weeks = [w for w in data.order_week if w >= date(2017, 5, 1)]
    week = c2.selectbox("Week starting", weeks, index=weeks.index(date(2018, 7, 30)))
    y = alt.Y(f"{metric}:Q", title=METRICS[metric].label, axis=alt.Axis(format=".0%" if metric == "late_rate" else ",.4~g"),
              scale=alt.Scale(zero=metric != "avg_review"))
    x = alt.X("order_week:T", title=None)
    st.altair_chart(alt.Chart(data).mark_line().encode(x=x, y=y) +
                    alt.Chart(data[data.order_week == week]).mark_point(size=140, filled=True, opacity=1, color="#d9480f").encode(x=x, y=y),
                    width="stretch")
    if st.button("Investigate", type="primary"):
        st.session_state.thread = str(uuid.uuid4())
        run({"metric": metric, "week": week.isoformat()}, st.session_state.thread)
        st.rerun()
    if st.session_state.get("thread"):
        # The queue tab may already show this report with its buttons; keep one set of controls.
        if st.session_state.get("queued") == st.session_state.thread:
            st.info("This report is open in the approval tab.")
        else:
            show(st.session_state.thread)
