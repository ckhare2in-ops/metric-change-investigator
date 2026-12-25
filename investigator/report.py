"""Write the approved report to reports/ and, if configured, post it to Slack."""
from pathlib import Path
from .brain import profile_text, seg_name
from .config import SLACK_WEBHOOK_URL
from .events import describe
from .metrics import METRICS

OUT = Path(__file__).resolve().parents[1] / "reports"


def slack(text: str):
    if SLACK_WEBHOOK_URL:
        import httpx
        httpx.post(SLACK_WEBHOOK_URL, json={"text": text}, timeout=10).raise_for_status()


def event_md(c):
    e = c.get("event")
    return (f"- Likely reason: **{e['title']}** ({e['event_date']}, {e['event_id']}, source: {e['source']}). {e['body']}" if e
            else "- Likely reason: no matching event in the log.")


def to_markdown(s) -> str:
    md = [f"# {METRICS[s['metric']].label}, week of {s['week']}", "", s["summary"], ""]
    for i, c in enumerate(s["causes"], 1):
        md += [f"## Cause {i}: {describe(c['dims'])}", "", f"- Segment: `{seg_name(c['dims'])}`",
               f"- Share of the change: {c['contribution'] * 100:.0f}%", f"- Driver: {c['driver'].replace('_', ' ')}",
               f"- Normal week -> this week: {profile_text(c['profile'])}", event_md(c), ""]
    if not s["causes"]:
        md += ["## Broad-based change", "", event_md(s["broad"]), ""]
    for q in s["all_queries"]:
        md += [f"**Follow-up query:** {q['purpose']}", "", "```sql", q["sql"], "```", "```", q["result"], "```", ""]
    if s["ruled_out"]:
        md += ["## Ruled out", ""] + [f"- {r}" for r in s["ruled_out"]]
    return "\n".join(md) + "\n"


def publish(s) -> str:
    OUT.mkdir(exist_ok=True)
    path = OUT / f"{s['schema']}_{s['metric']}_{s['week']}.md"
    path.write_text(to_markdown(s), encoding="utf-8")
    slack(s["summary"])
    return str(path)
