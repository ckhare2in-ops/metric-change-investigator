# Metric Change Investigator

A LangGraph agent that answers the question every analyst gets on Monday morning: **"Why did this metric change?"**
It watches weekly metrics, investigates unusual changes in 99,441 real orders from the Olist marketplace, separates several causes,
links them to business events, checks its own numbers, and waits for a person to approve the report.

**[Open the live demo](https://ckhare2in-ops.github.io/metric-change-investigator/)**: pick any marked week to replay its investigation. It currently shows the rules-only version; LLM scores are not in yet.

## A real example

Late deliveries jumped from 2.6% to 13.8% in the week of 30 July 2018. The obvious guess is slow couriers.
The agent found that customers in São Paulo state explain 51% of the jump, and that transit time there had not changed (4.0 to 3.9 days).
What changed was the **promise**: 18.5 days on average over the previous eight weeks, 10.7 days that week.

## How it works

```mermaid
flowchart LR
  S[Weekly scan] --> D[Detect] --> P[Plan]
  P --> I1[Investigate dimension 1] & I2[Investigate dimension 2] & I3[...]
  I1 & I2 & I3 --> V{Verify}
  V -- nothing survived --> P
  V --> E[Explore with SQL] --> C[Choose cause] --> L{Anything else<br/>still stand out?}
  L -- yes, set this cause aside --> P
  L -- no --> M[Match events] --> W[Write] --> K{Number check}
  K -- invented number --> W
  K --> R{Human review}
  R -- sent back with feedback --> P
  R -- approved --> O[Report and Slack]
```

| Decision | Who makes it |
|---|---|
| Which dimensions to test first | LLM |
| How much each segment explains, and whether that is unusual | Python |
| Follow-up SQL to separate overlapping explanations | LLM, through a SQL checker and a read-only database role |
| Which verified explanation is a real cause | LLM |
| Whether another cause remains once the first is set aside | Python |
| Which business event, if any, lies behind a cause | LLM, choosing only from retrieved events |
| Whether each number in the write-up exists in the evidence | Python |
| Whether the report goes out | A person |

**Verification** asks: if this segment had moved like the rest of the business, how much of the change would disappear?
An explanation survives if it accounts for at least 35% of the change with z of 2.5 or more, or at least 15% with z of 5 or more.

**Events** are retrieved by date window and Postgres full-text search. For delivery and review metrics the window looks past the order week,
because an order placed before a strike can still arrive late because of it. The real data is matched only against real public events
(`sql/events.sql`, with sources). Synthetic notes exist only in the test cases.

Paused investigations are stored in Postgres, so a report can be approved days later or after a restart.

## Evaluation

`evals/make_cases.py` changes real weeks on purpose: volume drops and spikes, price changes, cancellations, slow sellers, slow carriers,
bad reviews, overlaps of two segments, two separate causes at once, and broad changes with no single cause. Each case has an event log
with misleading notes: cancelled plans, other segments, effects in the wrong direction, and problems that had already ended.
Thresholds were tuned on 72 separate cases. The 60 test cases are only for reporting.

| Approach | Causes and drivers right | Event link right | Wrong event links |
|---|---|---|---|
| Rules only, no LLM | 48/60 (80%) | 14/60 (23%) | 48 |
| Never link an event | | 22/60 (37%) | 0 |
| Single LLM prompt | not run yet | not run yet | |
| LangGraph agent | not run yet | not run yet | |

Rules find causes well, so that is the bar for the LLM there. On events, the bar is 37%: what you score by never answering.
Search returned the true event in 36 of the 36 cases where it could be checked, so the hard part is judging the notes, not finding them.

## Run it

Needs Python 3.12+ and Docker (or your own Postgres; set `DATABASE_URL`).

```bash
docker compose up -d
pip install -r requirements.txt
cp env.example .env              # Windows: copy env.example .env ; then add GROQ_API_KEY
python scripts/setup_db.py       # downloads about 65 MB from Olist's public GitHub repository
python scan.py --since 2018-02-12 --model rules   # fill the approval queue (drop --model to use the LLM)
streamlit run app.py
```

One investigation from the command line: `python cli.py late_rate 2018-07-30`.
Weekly scan with cron: `0 7 * * 1  cd /path/to/project && python scan.py`

Evaluation (LLM runs save after every case and resume if a rate limit stops them):

```bash
python evals/make_cases.py --split test
python evals/run.py --approach rules
python evals/run.py --approach agent --pause 20
python evals/run.py --approach single_prompt --pause 20
```

Rebuild the demo page after those runs: `python scripts/export_demo.py --pause 20 --repo https://github.com/ckhare2in-ops/metric-change-investigator`

Tests: `python -m pytest`. They need the database but no API key.

## Limits

- The test notes are synthetic and written from templates. Real event logs are messier.
- Planted causes must move the metric enough to raise an alert, so large segments are over-represented.
- An event that fits in time, place and direction is a possible reason, not proof.
- An order counts as late in the week it was placed, so the late rate of a recent week is incomplete until its orders arrive.
- The public event list for the real data is short (four events), so most real changes will have no match.

Data: [Olist public dataset](https://github.com/olist/work-at-olist-data). Check its licence before any commercial use.
