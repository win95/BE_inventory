"""Row giống sqlite3.Row cho compat layer."""

import datetime
import decimal


def to_compat(value):
    """Đưa kiểu Postgres về kiểu mà code (viết cho SQLite) đang mong đợi.

    - datetime  -> chuỗi ISO UTC có múi giờ (code gọi datetime.fromisoformat,
      JSON ra FE là chuỗi như trước đây);
    - date      -> 'YYYY-MM-DD' (fact.date vốn là TEXT ở SQLite);
    - Decimal   -> float (SUM/AVG numeric; SQLite trả float).
    """
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=datetime.timezone.utc)
        return value.astimezone(datetime.timezone.utc).isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        return float(value)
    return value


class PgRow:
    __slots__ = ("_data", "_keys")

    def __init__(self, keys: list[str], values: tuple):
        self._keys = keys
        self._data = dict(zip(keys, (to_compat(v) for v in values), strict=True))

    def __getitem__(self, key: str | int):
        if isinstance(key, int):
            return self._data[self._keys[key]]
        return self._data[key]

    def keys(self):
        return self._keys

    def __iter__(self):
        return iter(self._data.values())


class PgCursorResult:
    def __init__(self, rows: list[PgRow], lastrowid: int | None = None, rowcount: int = -1):
        self._rows = rows
        self.lastrowid = lastrowid
        # sqlite3: số dòng bị INSERT/UPDATE/DELETE ảnh hưởng (-1 với SELECT).
        self.rowcount = rowcount

    def fetchone(self):
        if not self._rows:
            return None
        return self._rows[0]

    def fetchall(self):
        return self._rows