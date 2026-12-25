"""Synthetic event notes for the planted cases.

About 70% of planted causes get a true note. Every case also gets misleading notes:
  - a similar event for a segment that did not change,
  - the right segment and driver, but the plan was cancelled or postponed,
  - the right segment, but an event that would push the metric the other way,
  - the right segment, but over before the week began,
  - unrelated company news.
Wording differs from the column values (boleto -> "bank slip"), so keyword search alone is not enough.
"""
from datetime import date, timedelta
from investigator.events import STATES

PAY = {"boleto": "bank slip (boleto)", "credit_card": "credit card", "debit_card": "debit card", "voucher": "gift voucher"}
CATEGORY = {"bed_bath_table": "bedding, bath and table linen", "health_beauty": "cosmetics and personal care", "sports_leisure": "sporting goods",
            "computers_accessories": "PC accessories", "furniture_decor": "furniture and home decor", "housewares": "kitchen and household goods",
            "watches_gifts": "watches and gifts", "telephony": "phones and phone accessories", "auto": "car accessories", "toys": "toys",
            "garden_tools": "gardening tools", "perfumery": "perfume", "baby": "baby products", "stationery": "stationery"}


def who(dims):
    parts = []
    for d, v in sorted(dims.items()):
        parts.append({"customer_state": f"buyers in {STATES.get(v, v)}", "seller_state": f"merchants shipping from {STATES.get(v, v)}",
                      "seller_id": f"merchant {v[:8]}", "category": CATEGORY.get(v, v.replace('_', ' ')) + " listings",
                      "payment_type": f"{PAY.get(v, v)} checkouts"}[d])
    return " with ".join(parts) or "all buyers and merchants"


# (driver, up) -> notes that would cause that change
TRUE = {
    ("order_volume", False): [("Checkout fault", "A release broke the buy button for {w} for most of the week. Fixed the following Monday."),
                              ("Paid ads paused", "The ad account covering {w} was suspended, and traffic there fell sharply for days."),
                              ("Listings hidden by mistake", "A search index job removed most results for {w}. Restored after about six days.")],
    ("order_volume", True): [("Flash campaign live", "Free shipping and a homepage banner went live for {w} and ran all week."),
                             ("TV feature", "A popular morning show featured {w}, and visits multiplied within hours."),
                             ("Partner coupon launched", "A large cashback partner began promoting {w} this week.")],
    ("order_value", False): [("Price list error", "A bad upload cut prices heavily for {w}. It stayed live until the weekend."),
                             ("Clearance markdowns", "Deep markdowns took effect for {w}, so baskets became much cheaper.")],
    ("order_value", True): [("Price increase", "New, much higher prices took effect for {w}."),
                            ("Minimum basket rule", "A high minimum basket was switched on for {w}, so only large orders go through.")],
    ("cancellations", True): [("Fraud filter too strict", "After an update, the fraud filter voided most orders from {w} after payment."),
                              ("Stock sync failure", "Stock counts for {w} were wrong, and staff had to void many paid orders.")],
    ("seller_dispatch", True): [("Packing backlog", "Staff shortages left parcels from {w} waiting one to three weeks before handover."),
                                ("Label printer outage", "Shipping labels could not be printed for {w}, so parcels piled up before pickup.")],
    ("carrier_transit", True): [("Sorting hub closed", "The hub handling parcels for {w} flooded, and trucks were rerouted for two weeks."),
                                ("Carrier strike", "Drivers on the routes serving {w} stopped work, leaving parcels stuck on the road.")],
    ("order_experience", False): [("Faulty batch", "Many complaints about damaged or wrong items from {w}, although parcels arrived on time."),
                                  ("Misleading photos", "New product photos for {w} did not match what buyers received.")],
}
TRUE[("late_delivery", True)] = TRUE[("carrier_transit", True)]
# What would push the metric the other way
OPPOSITE = {("order_volume", False): ("order_volume", True), ("order_volume", True): ("order_volume", False),
            ("order_value", False): ("order_value", True), ("order_value", True): ("order_value", False),
            ("cancellations", True): ("order_volume", True)}
FASTER = ("Faster handling", "A new process for {w} shortened delivery times and won praise from buyers.")
NOT_LIVE = ["Planned: {t}", "{t} (cancelled)"]
NEWS = [("Office move", "The support team moved to the fourth floor."), ("New logo approved", "The brand team will roll out the new logo next quarter."),
        ("Quarterly town hall", "Leadership shared the hiring plan."), ("Data warehouse upgrade", "Reporting tables were migrated overnight with no impact on the shop."),
        ("Supplier dinner", "The partnerships team hosted twenty merchants.")]
BROAD = {False: ("Payment provider down", "Checkout failed for every buyer on and off through the week."),
         True: ("Sitewide sale", "Discounts ran on the whole catalogue all week.")}


def other_segment(dims, orders, rng):
    d = str(rng.choice(["customer_state", "seller_state", "category", "payment_type"]))
    options = [v for v in orders[d].value_counts().index[:10] if v not in dims.values() and v not in ("unknown", "not_defined")]
    return {d: str(rng.choice(options))}


def make_notes(case, orders, rng):
    wk = date.fromisoformat(case["week"])
    notes = []

    def add(title, body, lo, hi):
        n = {"title": title, "body": body, "event_date": (wk + timedelta(days=int(rng.integers(lo, hi + 1)))).isoformat()}
        notes.append(n); return n
    pick = lambda xs: xs[rng.integers(len(xs))]
    all_dims = {k: v for c in case["causes"] for k, v in c["dims"].items()}
    for c in case["causes"]:
        c["_note"] = None
        broad, key = not c["dims"], (c["driver"], c["up"])
        if rng.random() < 0.7:
            t, b = BROAD[c["up"]] if broad else pick(TRUE[key])
            c["_note"] = add(t, b.format(w=who(c["dims"])), -1, 1)
        key = ("order_volume", False) if broad else key
        w = who(c["dims"])
        t, b = pick(TRUE[key])
        add(pick(NOT_LIVE).format(t=t), f"This did not happen: {'maintenance' if key[1] is False else 'the change'} for {w} was called off "
            "before it started, and nothing was altered." if rng.random() < 0.5 else
            f"Postponed to next quarter. Nothing has changed yet for {w}.", -3, 1)
        t, b = pick(TRUE[OPPOSITE[key]]) if key in OPPOSITE else FASTER
        add(t, b.format(w=w), -2, 1)
        t, b = pick(TRUE[key])
        add(t + " resolved", f"An earlier problem or offer affecting {w} ended today. Everything is back to normal.", -20, -10)
    key = next(((c["driver"], c["up"]) for c in case["causes"] if c["dims"]), ("order_volume", case["causes"][0]["up"]))
    for _ in range(3):
        t, b = pick(TRUE[key])
        add(t, b.format(w=who(other_segment(all_dims, orders, rng))), -2, 2)
    for i in rng.permutation(len(NEWS))[:3]:
        add(*NEWS[i], -18, 3)
    order = rng.permutation(len(notes))
    for n, i in enumerate(order, 1):  # ids and order say nothing about which note is true
        notes[i]["event_id"] = f"EV-{n:02d}"
    for c in case["causes"]:
        note = c.pop("_note"); c["event_id"] = note["event_id"] if note else None
    return [notes[i] for i in order]
