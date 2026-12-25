-- One row per order: the only table the agent can see.
DROP SCHEMA IF EXISTS mart CASCADE; CREATE SCHEMA mart;
CREATE TABLE mart.orders_fact AS
WITH items AS (
  SELECT order_id, sum(price) AS revenue,
         (array_agg(seller_id  ORDER BY price DESC, order_item_id))[1] AS seller_id,
         (array_agg(product_id ORDER BY price DESC, order_item_id))[1] AS product_id
  FROM raw.order_items GROUP BY 1),
pay AS (
  SELECT order_id, (array_agg(payment_type ORDER BY payment_value DESC, payment_sequential))[1] AS payment_type
  FROM raw.order_payments GROUP BY 1),
rev AS (
  SELECT order_id, avg(review_score)::float8 AS review_score FROM raw.order_reviews GROUP BY 1)
SELECT o.order_id,
       date_trunc('week', o.order_purchase_timestamp)::date AS order_week,
       c.customer_state,
       coalesce(i.seller_id, 'unknown')    AS seller_id,
       coalesce(s.seller_state, 'unknown') AS seller_state,
       coalesce(t.product_category_name_english, p.product_category_name, 'unknown') AS category,
       coalesce(pay.payment_type, 'unknown') AS payment_type,
       (o.order_status IN ('canceled','unavailable'))::int AS is_canceled,
       coalesce(i.revenue, 0)::float8 AS order_value,
       extract(epoch FROM o.order_delivered_carrier_date - o.order_purchase_timestamp)/86400.0::float8 AS dispatch_days,
       extract(epoch FROM o.order_delivered_customer_date - o.order_delivered_carrier_date)/86400.0::float8 AS transit_days,
       extract(epoch FROM o.order_delivered_customer_date - o.order_estimated_delivery_date)/86400.0::float8 AS days_vs_promise,
       (o.order_delivered_customer_date > o.order_estimated_delivery_date)::int AS is_late,
       rev.review_score
FROM raw.orders o
JOIN raw.customers c USING (customer_id)
LEFT JOIN items i USING (order_id) LEFT JOIN pay USING (order_id) LEFT JOIN rev USING (order_id)
LEFT JOIN raw.sellers s ON s.seller_id = i.seller_id
LEFT JOIN raw.products p ON p.product_id = i.product_id
LEFT JOIN raw.category_translation t ON t.product_category_name = p.product_category_name;
ALTER TABLE mart.orders_fact
  ALTER dispatch_days TYPE float8, ALTER transit_days TYPE float8, ALTER days_vs_promise TYPE float8;
CREATE INDEX ON mart.orders_fact (order_week);
ANALYZE mart.orders_fact;
