-- Retail reporting queries for PostgreSQL, intended for psql.
-- Edit these values before running. Dates are inclusive; SQL uses an exclusive end bound.
\set start_date '2026-11-24'
\set end_date   '2026-12-23'
\set store_id   101

-- 1) Daily summary per store
-- COUNT(DISTINCT sku) is unique products observed that day. The other totals are
-- summed at the event grain because the source has multiple event rows per SKU.
BEGIN TRANSACTION READ ONLY;
SELECT sales_date::date AS sales_day,
       store_id,
       MAX(store_name) AS store_name,
       COUNT(DISTINCT sku) AS unique_products,
       COALESCE(SUM(total_qty_sold), 0) AS quantity_sold,
       COALESCE(SUM(total_revenue), 0) AS sales_amount,
       COALESCE(SUM(total_discount), 0) AS discount_amount
FROM public.sales_transaction_events
WHERE sales_date >= :'start_date'::date
  AND sales_date < (:'end_date'::date + 1)
GROUP BY sales_date::date, store_id
ORDER BY sales_day, store_id;
COMMIT;

-- 2) Department sales per day for one store
BEGIN TRANSACTION READ ONLY;
SELECT sales_date::date AS sales_day,
       COALESCE(category_name, 'UNKNOWN') AS department,
       COUNT(DISTINCT sku) AS unique_products,
       COALESCE(SUM(total_qty_sold), 0) AS quantity_sold,
       COALESCE(SUM(total_revenue), 0) AS sales_amount,
       COALESCE(SUM(total_discount), 0) AS discount_amount
FROM public.sales_transaction_events
WHERE store_id = :store_id
  AND sales_date >= :'start_date'::date
  AND sales_date < (:'end_date'::date + 1)
GROUP BY sales_date::date, COALESCE(category_name, 'UNKNOWN')
ORDER BY sales_day, sales_amount DESC, department;
COMMIT;

-- 3) Product detail for one store. Each large source is aggregated/reduced to
-- one row per store/SKU before joining, avoiding row multiplication.
-- Stock and shelf locations are limited to products appearing in the sales window.
BEGIN TRANSACTION READ ONLY;
WITH sales_by_product AS (
    SELECT store_id,
           sku,
           SUM(total_qty_sold) AS quantity_sold,
           SUM(total_revenue) AS sales_amount,
           SUM(total_discount) AS discount_amount,
           COUNT(DISTINCT sales_date::date) AS days_sold,
           MAX(sales_date::date) AS last_sale_date
    FROM public.sales_transaction_events
    WHERE store_id = :store_id
      AND sales_date >= :'start_date'::date
      AND sales_date < (:'end_date'::date + 1)
    GROUP BY store_id, sku
), latest_stock AS (
    SELECT DISTINCT ON (i.store_id, i.sku)
           i.store_id, i.sku, i.store_qty, i.qty, i.inventory_date, i.updated_at
    FROM public.store_boh_inventory AS i
    JOIN sales_by_product AS s ON s.store_id = i.store_id AND s.sku = i.sku
    WHERE i.store_id = :store_id
      AND i.inventory_date < (:'end_date'::date + 1)
    ORDER BY i.store_id, i.sku, i.inventory_date DESC, i.updated_at DESC NULLS LAST
), shelf_locations AS (
    SELECT l.store_id,
           l.sku,
           STRING_AGG(
               CONCAT_WS(' / ', NULLIF(l.area, ''),
                         'qty ' || COALESCE(l.location_qty_units::text, '0')),
               '; ' ORDER BY l.area
           ) AS shelf_location,
           SUM(l.location_qty_units) AS shelf_qty
    FROM public.product_location_profile AS l
    JOIN sales_by_product AS s ON s.store_id = l.store_id AND s.sku = l.sku
    WHERE l.store_id = :store_id
    GROUP BY l.store_id, l.sku
)
SELECT s.sku,
       COALESCE(p.name, se.product_name) AS product_name,
       COALESCE(p.brand, se.brand) AS brand,
       COALESCE(p.category, se.category_name) AS category,
       p.sub_category,
       p.retail_price,
       p.unit_landed_cost,
       p.min_stock,
       p.max_stock,
       s.quantity_sold,
       s.sales_amount,
       s.discount_amount,
       s.days_sold,
       s.last_sale_date,
       ls.store_qty AS latest_store_stock,
       ls.qty AS latest_inventory_qty,
       ls.inventory_date AS stock_date,
       loc.shelf_location,
       loc.shelf_qty
FROM sales_by_product AS s
LEFT JOIN public.product_profile AS p ON p.sku = s.sku
LEFT JOIN latest_stock AS ls ON ls.store_id = s.store_id AND ls.sku = s.sku
LEFT JOIN shelf_locations AS loc ON loc.store_id = s.store_id AND loc.sku = s.sku
LEFT JOIN LATERAL (
    SELECT e.product_name, e.brand, e.category_name
    FROM public.sales_transaction_events AS e
    WHERE e.store_id = s.store_id AND e.sku = s.sku
      AND e.sales_date >= :'start_date'::date
      AND e.sales_date < (:'end_date'::date + 1)
    ORDER BY e.sales_date DESC, e.sale_time DESC NULLS LAST
    LIMIT 1
) AS se ON TRUE
ORDER BY s.sales_amount DESC NULLS LAST, s.sku;
COMMIT;

-- 4) Latest available dates (overall, independent of selected report range)
BEGIN TRANSACTION READ ONLY;
SELECT (SELECT MAX(sales_date)::date
        FROM public.sales_transaction_events) AS latest_sales_date,
       (SELECT MAX(inventory_date)::date
        FROM public.store_boh_inventory) AS latest_stock_date;
COMMIT;

-- Optional latest dates for the selected store:
BEGIN TRANSACTION READ ONLY;
SELECT (SELECT MAX(sales_date)::date
        FROM public.sales_transaction_events WHERE store_id = :store_id) AS latest_store_sales_date,
       (SELECT MAX(inventory_date)::date
        FROM public.store_boh_inventory WHERE store_id = :store_id) AS latest_store_stock_date;
COMMIT;

-- EXPLAIN / timing: copy one SELECT (not its BEGIN/COMMIT) below, prefix it with
-- EXPLAIN (ANALYZE, BUFFERS, VERBOSE, SETTINGS), and run it in a read-only tx.
-- EXPLAIN ANALYZE executes the SELECT; it does not modify data. Compare planning
-- and execution time, actual vs estimated rows, shared hit/read blocks, and scan
-- type. Use the same date/store parameters for comparable runs.
