"""Find business events that could explain a cause: a date window plus Postgres full-text ranking."""
import re
from datetime import date, timedelta
from . import db

LOOKBACK_DAYS, TOP_K = 21, 8
# Orders placed this week are delivered and reviewed later, so later events can still affect them.
LOOKAHEAD_DAYS = {"revenue": 6, "late_rate": 20, "avg_review": 20}
STATES = dict(AC="Acre", AL="Alagoas", AM="Amazonas", AP="Amapá", BA="Bahia", CE="Ceará", DF="Distrito Federal",
              ES="Espírito Santo", GO="Goiás", MA="Maranhão", MG="Minas Gerais", MS="Mato Grosso do Sul", MT="Mato Grosso",
              PA="Pará", PB="Paraíba", PE="Pernambuco", PI="Piauí", PR="Paraná", RJ="Rio de Janeiro", RN="Rio Grande do Norte",
              RO="Rondônia", RR="Roraima", RS="Rio Grande do Sul", SC="Santa Catarina", SE="Sergipe", SP="São Paulo", TO="Tocantins")
PAYMENTS = {"boleto": "boleto", "credit_card": "credit card", "debit_card": "debit card", "voucher": "voucher"}
DRIVER_WORDS = {"order_volume": "orders sales campaign promotion outage", "order_value": "price discount pricing",
                "cancellations": "cancelled cancellation stock fraud", "seller_dispatch": "warehouse dispatch handover packing",
                "carrier_transit": "carrier transit road strike delivery", "shorter_promise": "promise estimate delivery",
                "late_delivery": "delay carrier warehouse delivery", "order_experience": "quality defect wrong item complaints",
                "broad_based": "nationwide national country across Brazil every all customers site"}


def readable(dim: str, value: str) -> str:
    if dim.endswith("_state"):
        return STATES.get(value, value)
    if dim == "seller_id":
        return value[:8]
    return PAYMENTS.get(value, value.replace("_", " "))


def describe(dims: dict) -> str:
    """Plain-language name of a segment."""
    words = {"customer_state": "customers in {}", "seller_state": "sellers based in {}", "seller_id": "seller {}",
             "category": "{} products", "payment_type": "{} payments"}
    return " and ".join(words[d].format(readable(d, v)) for d, v in dims.items()) or "the whole business"


def search(cause: dict, metric: str, week: str, schema="mart") -> list[dict]:
    """Events close enough in time to matter, most relevant first."""
    wk = date.fromisoformat(week)
    text = " ".join([readable(d, v) for d, v in cause["dims"].items()] + [DRIVER_WORDS.get(cause["driver"], "")])
    query = " or ".join(dict.fromkeys(re.findall(r"\w+", text))) or "the"
    df = db.read("""SELECT event_id, event_date::text AS event_date, title, body, source,
                           ts_rank(to_tsvector('english', title || ' ' || body), q)::float8 AS rank
                    FROM events, websearch_to_tsquery('english', %s) q
                    WHERE event_date BETWEEN %s AND %s ORDER BY rank DESC, event_date DESC, event_id LIMIT %s""",
                 [query, wk - timedelta(days=LOOKBACK_DAYS), wk + timedelta(days=LOOKAHEAD_DAYS[metric]), TOP_K], schema)
    return df.to_dict("records")
