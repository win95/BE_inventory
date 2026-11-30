"""Cache trong tiến trình cho /v1/* (BE 31-35, Docs §8.3).

BE chưa có Redis nên dùng dict TTL trong tiến trình (điểm thay sau: thay
lớp này bằng Redis, giữ nguyên hàm get/set/clear — router không đổi).
- TTL theo tầng: Khách 24h, Lead/Tài khoản 1h (khung §7).
- Key LUÔN gồm tier + endpoint + tham số đã chuẩn hóa — Khách không bao
  giờ nhận được response đã cache của Lead (rò rỉ tầng).
- Xóa toàn bộ sau mỗi lần ETL thành công (BE 29).
"""

import threading
import time

from .. import config

_store: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()


def _ttl_seconds(tier: str) -> int:
    if tier == "guest":
        return config.DATA_API_GUEST_CACHE_TTL_SECONDS
    return config.DATA_API_LEAD_CACHE_TTL_SECONDS


def make_key(tier: str, endpoint: str, params: dict) -> str:
    parts = [f"{k}={v}" for k, v in sorted(params.items()) if v is not None]
    return f"{tier}:{endpoint}?" + "&".join(parts)


def get(key: str):
    now = time.monotonic()
    with _lock:
        item = _store.get(key)
        if item is None:
            return None
        expires_at, value = item
        if now >= expires_at:
            _store.pop(key, None)
            return None
        return value


def set(key: str, value: object, tier: str) -> None:
    with _lock:
        _store[key] = (time.monotonic() + _ttl_seconds(tier), value)


def clear() -> int:
    """Xóa toàn bộ cache (gọi sau ETL). Trả số mục đã xóa."""
    with _lock:
        n = len(_store)
        _store.clear()
        return n


def size() -> int:
    with _lock:
        return len(_store)
