-- Ask your DBA to run this once (needs table owner rights).
-- Run check_db.py first: if a similar index already exists, skip it.
-- CONCURRENTLY does not block inserts. Run each statement on its own (not inside a transaction).
-- If the table is partitioned, remove CONCURRENTLY and run it outside busy hours.

-- One store + date range
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ste_store_date
    ON public.sales_transaction_events (store_id, sales_date)
    INCLUDE (category_name, sku, total_qty_sold, total_revenue);

-- "All stores" + date range
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_ste_date
    ON public.sales_transaction_events (sales_date);
