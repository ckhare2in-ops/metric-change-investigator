"""The investigation workflow.

detect -> plan -> investigate (parallel) -> verify -> explore -> choose -> residual -> match_events -> write -> check -> review -> publish
           ^---- nothing survived -------------|                             |                           ^--------|        |
           ^---- the rest still looks abnormal: look for another cause -------|                        invented number      |
           ^---- reviewer sends it back ------------------------------------------------------------------------------------|
"""
import operator
from typing import Annotated, TypedDict
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt
from . import analysis, events, report
from .brain import RulesBrain, report_evidence, seg_name, unsupported_numbers
from .config import MAX_CAUSES, MAX_ROUNDS
from .metrics import DIMENSIONS


class State(TypedDict, total=False):
    metric: str
    week: str
    schema: str
    alert: dict
    search: str        # which search the findings belong to: one per cause and per revision
    revision: int
    round: int
    plan: list
    reasoning: str
    findings: Annotated[list, operator.add]
    tested: list
    verified: list
    rejected: list
    ruled_out: list
    queries: list
    all_queries: list
    causes: list
    residual: dict
    more: bool
    broad: dict
    summary: str
    problem: str
    attempts: int
    feedback: str
    status: str
    report_path: str


def build(brain, checkpointer=None):
    found = lambda s: [c["dims"] for c in s["causes"]]

    def fresh(revision, n_causes):
        return {"search": f"{revision}-{n_causes}", "round": 0, "tested": [], "verified": [], "rejected": [], "queries": []}

    def detect(s):
        schema = s.get("schema", "mart")
        return {"schema": schema, "alert": analysis.detect(s["metric"], s["week"], schema), "causes": [], "revision": 0,
                "all_queries": [], "ruled_out": [], "feedback": "", "residual": {"abnormal": True, "pct": 0.0, "z": 0.0}, **fresh(0, 0)}

    def plan(s):
        dims, why = brain.plan(s)
        return {"plan": dims, "reasoning": why, "round": s["round"] + 1}

    def fan_out(s):
        return [Send("investigate", {**{k: s[k] for k in ("metric", "week", "schema", "search", "causes", "alert")}, "dim": d})
                for d in s["plan"]] or "verify"

    def investigate(s):
        rows = analysis.breakdown(s["metric"], s["week"], s["dim"], s["schema"], exclude=found(s), change=s["alert"]["change"])
        return {"findings": [{**f, "search": s["search"]} for f in rows]}

    def verify(s):
        ok, rejected = {}, []
        args = (s["metric"], s["week"])
        for f in (f for f in s.get("findings", []) if f["search"] == s["search"]):
            good, why = analysis.verify(f)
            if not good:
                rejected.append(f"{seg_name(f['dims'])}: {why}"); continue
            ok.setdefault(tuple(sorted(f["dims"].items())), f)
            inner = analysis.narrow(*args, f, s["schema"], found(s))
            if inner and analysis.verify(inner)[0]:
                ok.setdefault(tuple(sorted(inner["dims"].items())), inner)
        verified = [{**f, "profile": analysis.profile(*args, f["dims"], s["schema"], found(s))}
                    for f in sorted(ok.values(), key=lambda f: -min(f["share"], 1))][:6]
        return {"verified": verified, "rejected": rejected, "tested": sorted({*s["tested"], *s["plan"]})}

    def after_verify(s):
        untested = set(DIMENSIONS) - set(s["tested"])
        return "plan" if not s["verified"] and untested and s["round"] < MAX_ROUNDS else "explore"

    def explore(s):
        q = brain.explore(s)
        return {"queries": q, "all_queries": s["all_queries"] + q}

    def choose(s):
        c = brain.choose(s)
        keep = s["ruled_out"] or s["rejected"]  # what was ruled out on the full data
        return {"causes": s["causes"] + [c] if c else s["causes"], "more": bool(c), "ruled_out": keep}

    def residual(s):
        """Set the causes found so far aside and look at what is left."""
        if not s["causes"]:
            return {"more": False}
        left = analysis.residual(s["metric"], s["week"], s["alert"], s["causes"], s["schema"])
        more = s["more"] and left["abnormal"] and len(s["causes"]) < MAX_CAUSES
        out = {"residual": left, "more": more}
        return {**out, **fresh(s["revision"], len(s["causes"]))} if more else out

    def match_events(s):
        shares = analysis.attribute(s["metric"], s["week"], s["causes"], s["schema"]) if s["causes"] else []
        def link(cause):
            options = events.search(cause, s["metric"], s["week"], s["schema"])
            e, why = brain.match_event(s, cause, options)
            return {**cause, "event": e, "event_reason": why, "events_seen": [x["event_id"] for x in options]}
        return {"causes": [link({**c, "contribution": x}) for c, x in zip(s["causes"], shares)], "attempts": 0, "problem": "",
                "broad": {} if s["causes"] else link({"dims": {}, "driver": "broad_based"})}

    def write(s):
        return {"summary": brain.write(s, s["problem"]), "attempts": s["attempts"] + 1}

    def check(s):
        """Every number in the summary must exist in the evidence."""
        bad = unsupported_numbers(s["summary"], report_evidence(s))
        if not bad:
            return {"problem": ""}
        if s["attempts"] < 2:
            return {"problem": f"These numbers are not in the evidence: {', '.join(bad)}. Rewrite without them."}
        return {"problem": "", "summary": RulesBrain().write(s)}

    def review(s):
        answer = interrupt({"summary": s["summary"]})
        if answer.get("approved"):
            return Command(goto="publish", update={"status": "approved"})
        rev = s["revision"] + 1
        return Command(goto="plan", update={"feedback": str(answer.get("feedback", ""))[:500], "revision": rev, "causes": [],
                                            "all_queries": [], "ruled_out": [], "status": "sent back", **fresh(rev, 0)})

    def publish(s):
        return {"report_path": report.publish(s), "status": "published"}

    g = StateGraph(State)
    for fn in (detect, plan, investigate, verify, explore, choose, residual, match_events, write, check, publish):
        g.add_node(fn.__name__ if fn is not residual else "check_rest", fn)
    g.add_node("review", review, destinations=("publish", "plan"))
    g.add_edge(START, "detect"); g.add_edge("detect", "plan")
    g.add_conditional_edges("plan", fan_out, ["investigate", "verify"])
    g.add_edge("investigate", "verify")
    g.add_conditional_edges("verify", after_verify, ["plan", "explore"])
    g.add_edge("explore", "choose"); g.add_edge("choose", "check_rest")
    g.add_conditional_edges("check_rest", lambda s: "plan" if s["more"] else "match_events", ["plan", "match_events"])
    g.add_edge("match_events", "write"); g.add_edge("write", "check")
    g.add_conditional_edges("check", lambda s: "write" if s["problem"] else "review", ["write", "review"])
    g.add_edge("publish", END)
    return g.compile(checkpointer=checkpointer)
