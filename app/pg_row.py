"""Row giống sqlite3.Row cho compat layer."""


class PgRow:
    __slots__ = ("_data", "_keys")

    def __init__(self, keys: list[str], values: tuple):
        self._keys = keys
        self._data = dict(zip(keys, values, strict=True))

    def __getitem__(self, key: str | int):
        if isinstance(key, int):
            return self._data[self._keys[key]]
        return self._data[key]

    def keys(self):
        return self._keys

    def __iter__(self):
        return iter(self._data.values())


class PgCursorResult:
    def __init__(self, rows: list[PgRow], lastrowid: int | None = None):
        self._rows = rows
        self.lastrowid = lastrowid

    def fetchone(self):
        if not self._rows:
            return None
        return self._rows[0]

    def fetchall(self):
        return self._rows