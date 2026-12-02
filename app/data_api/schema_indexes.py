"""Index SQLite phục vụ truy vấn Data API (idempotent, không DROP dữ liệu)."""

import sqlite3

_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_fact_date_province_venue
    ON fact_daily_metrics (date, province, venue_type);
CREATE INDEX IF NOT EXISTS idx_fact_date_venue
    ON fact_daily_metrics (date, venue_type);
CREATE INDEX IF NOT EXISTS idx_hex_date_res_province
    ON fact_hex (date, res, province);
CREATE INDEX IF NOT EXISTS idx_provinces_region
    ON provinces (region);
CREATE INDEX IF NOT EXISTS idx_agg_national_daily_date
    ON agg_national_daily (date);
CREATE INDEX IF NOT EXISTS idx_etl_runs_status_id
    ON etl_runs (status, id);
"""


def ensure_data_api_indexes(conn: sqlite3.Connection) -> None:
    """CREATE INDEX IF NOT EXISTS — gọi lúc startup ETL scheduler / đầu run_etl."""
    conn.executescript(_INDEX_SQL)
    conn.commit()