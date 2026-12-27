-- DBA script template. Replace dashboard_reader with the desired login role.
-- No password is included. Create/set the credential through your approved
-- secret-management process (for example, CREATE ROLE ... LOGIN PASSWORD ...).
-- Run as a database administrator. This role receives SELECT only on the listed
-- report tables; user/personal tables are deliberately omitted.

CREATE ROLE dashboard_reader NOLOGIN;
-- If a login role already exists, omit CREATE ROLE and grant this group role:
-- GRANT dashboard_reader TO your_login_role;

ALTER ROLE dashboard_reader SET default_transaction_read_only = on;
ALTER ROLE dashboard_reader SET statement_timeout = '60s';
ALTER ROLE dashboard_reader SET idle_in_transaction_session_timeout = '60s';

GRANT CONNECT ON DATABASE vrm_predictive_db TO dashboard_reader;
GRANT USAGE ON SCHEMA public TO dashboard_reader;
GRANT USAGE ON SCHEMA vrm TO dashboard_reader;

GRANT SELECT ON TABLE
    public.sales_transaction_events,
    public.store_boh_inventory,
    public.product_profile,
    public.product_location_profile,
    vrm.dim_store
TO dashboard_reader;

-- Do not grant SELECT ON ALL TABLES IN SCHEMA: that could expose user tables.
-- If the dashboard needs more tables, add only individually reviewed tables.
-- This role owns no objects and receives no INSERT/UPDATE/DELETE/DDL privileges.
