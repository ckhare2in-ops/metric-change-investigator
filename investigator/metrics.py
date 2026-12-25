"""Metric and dimension definitions: the single source of truth for every query."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    label: str
    num: str          # aggregated column used as numerator
    den: str | None   # None = additive metric
    unit: str
    drivers: dict     # driver key -> plain-English meaning


METRICS = {
    "revenue": Metric("Weekly revenue", "revenue", None, "R$", {
        "order_volume": "number of orders placed",
        "order_value": "average value per order",
        "cancellations": "share of orders cancelled"}),
    "late_rate": Metric("Late delivery rate", "late", "delivered", "%", {
        "seller_dispatch": "days for the seller to hand over the parcel",
        "carrier_transit": "days in transit with the carrier",
        "shorter_promise": "days promised to the customer at checkout"}),
    "avg_review": Metric("Average review score", "review_sum", "review_n", "stars", {
        "late_delivery": "late deliveries pulling scores down",
        "order_experience": "scores changed without a matching change in lateness"}),
}

DIMENSIONS = {
    "customer_state": "Brazilian state of the customer",
    "seller_state": "Brazilian state of the seller",
    "seller_id": "main seller on the order",
    "category": "main product category",
    "payment_type": "main payment method",
}

# Aggregates fetched for every segment and week.
AGG_SQL = """
  count(*)::float8                                        AS placed,
  sum(is_canceled)::float8                                AS canceled,
  coalesce(sum(order_value) FILTER (WHERE is_canceled=0),0)::float8 AS revenue,
  coalesce(sum(is_late),0)::float8                        AS late,
  count(is_late)::float8                                  AS delivered,
  coalesce(sum(dispatch_days) FILTER (WHERE is_late IS NOT NULL),0)::float8 AS dispatch_sum,
  coalesce(sum(transit_days)  FILTER (WHERE is_late IS NOT NULL),0)::float8 AS transit_sum,
  coalesce(sum(dispatch_days + transit_days - days_vs_promise) FILTER (WHERE is_late IS NOT NULL),0)::float8 AS promise_sum,
  coalesce(sum(review_score),0)::float8                   AS review_sum,
  count(review_score)::float8                             AS review_n"""

COLUMNS_DOC = """orders_fact, one row per order:
order_week date (Monday), customer_state text, seller_state text, seller_id text, category text, payment_type text,
is_canceled int (0/1), order_value float (R$; revenue = sum(order_value) where is_canceled=0),
dispatch_days float, transit_days float, days_vs_promise float (positive = late),
is_late int (0/1, NULL if not delivered), review_score float (1-5, NULL if none)"""
