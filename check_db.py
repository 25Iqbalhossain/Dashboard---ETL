"""Read-only database connection and schema check for the FastAPI backend."""
import sys

from backend import services

try:
    stores = services.load_stores()
    print("Stores found:", len(stores))
    cols = ", ".join([services.COL_STORE_ID, services.COL_DATE, services.COL_DEPARTMENT,
                       services.COL_PRODUCT, services.COL_QTY, services.COL_AMOUNT])
    services.run_query(f"SELECT {cols} FROM {services.SALES_TABLE} LIMIT 1")
    print("Sales table and columns: OK")
    latest = services.run_query(f"SELECT MAX({services.COL_DATE}) AS d FROM {services.SALES_TABLE}")
    print("Latest sales date:", latest["d"].iloc[0])
    schema, _, table = services.SALES_TABLE.rpartition(".")
    indexes = services.run_query(
        "SELECT indexdef FROM pg_indexes WHERE schemaname=:schema AND tablename=:table",
        {"schema": schema or "public", "table": table})
    print("Existing indexes on the sales table:")
    for definition in indexes["indexdef"]:
        print("  ", definition)
    print("Connection OK")
except Exception as exc:
    print("FAILED:", exc)
    sys.exit(1)
