"""Index Data API — DDL trong db/awing_schema.sql; module giữ để compat import cũ."""


def ensure_data_api_indexes(conn) -> None:
    """No-op: index tạo bởi DDL platform / be-db init."""
    return None