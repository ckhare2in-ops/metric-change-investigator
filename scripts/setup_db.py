"""Download the Olist CSVs (if missing), load them and build mart.orders_fact."""
import sys, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
from investigator import db

BASE = "https://raw.githubusercontent.com/olist/work-at-olist-data/master/datasets/"
FILES = {"orders": "olist_orders_dataset.csv", "order_items": "olist_order_items_dataset.csv",
         "customers": "olist_customers_dataset.csv", "order_payments": "olist_order_payments_dataset.csv",
         "order_reviews": "olist_order_reviews_dataset.csv", "products": "olist_products_dataset.csv",
         "sellers": "olist_sellers_dataset.csv", "category_translation": "product_category_name_translation.csv"}
TYPES = {"price": "float8", "payment_value": "float8", "review_score": "int", "order_item_id": "int",
         "payment_sequential": "int", "order_purchase_timestamp": "timestamp",
         "order_delivered_carrier_date": "timestamp", "order_delivered_customer_date": "timestamp",
         "order_estimated_delivery_date": "timestamp"}


def main():
    data = ROOT / "data"; data.mkdir(exist_ok=True)
    db.ensure_readonly_role()
    with db.admin() as con:
        con.execute("DROP SCHEMA IF EXISTS raw CASCADE; CREATE SCHEMA raw")
        for table, fname in FILES.items():
            path = data / fname
            if not path.exists():
                print("downloading", fname); urllib.request.urlretrieve(BASE + fname, path)
            text = path.read_text(encoding="utf-8-sig")
            cols = [c.strip().strip('"') for c in text.split("\n", 1)[0].split(",")]
            con.execute(f"CREATE TABLE raw.{table} (" + ",".join(f'"{c}" {TYPES.get(c, "text")}' for c in cols) + ")")
            with con.cursor().copy(f"COPY raw.{table} FROM STDIN WITH (FORMAT csv, HEADER true)") as cp:
                cp.write(text)
            print(f"raw.{table}: {con.execute(f'SELECT count(*) FROM raw.{table}').fetchone()[0]:,} rows")
        con.execute((ROOT / "sql" / "mart.sql").read_text(encoding="utf-8"))
        con.execute((ROOT / "sql" / "events.sql").read_text(encoding="utf-8"))
        db.grant_read("mart", con)
        print(f"mart.orders_fact: {con.execute('SELECT count(*) FROM mart.orders_fact').fetchone()[0]:,} rows")


if __name__ == "__main__":
    main()
