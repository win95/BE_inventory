"""Cache cho /v1/* (BE 31-35, Docs §8.3; Redis `redis-be` 01/12/2026)."""

import json
import logging
import threading
import time

from .. import redis_client
from ..core import config

_store: dict[str, tuple[float, object]] = {}
# Kho stale: bản tốt cuối cùng của mỗi key, KHÔNG hết hạn theo TTL tầng
# (Redis: TTL riêng DATA_API_STALE_CACHE_TTL_SECONDS, mặc định 7 ngày;
# dict: không hết hạn). Chỉ dùng khi truy vấn lỗi kết nối DB.
_stale_store: dict[str, object] = {}
_lock = threading.Lock()

logger = logging.getLogger("awing.backend.data_cache")

_DATA_PREFIX = "data:"
_STALE_PREFIX = "data:stale:"
# Generation: ngoài prefix `data:` để clear() không xoá nhầm; giá trị là
# token ngẫu nhiên theo thời gian (so sánh khác nhau, không phải bộ đếm →
# Redis mất key/reset cũng không làm process nào bỏ sót thay đổi).
_GEN_KEY = "datagen"
_GEN_CHECK_INTERVAL_SECONDS = 5.0
_UNSET = object()
_seen_gen: object = _UNSET
_gen_checked_at = float("-inf")


def _ttl_seconds(tier: str) -> int:
    if tier == "guest":
        return config.DATA_API_GUEST_CACHE_TTL_SECONDS
    return config.DATA_API_LEAD_CACHE_TTL_SECONDS


def make_key(tier: str, endpoint: str, params: dict) -> str:
    parts = [f"{k}={v}" for k, v in sorted(params.items()) if v is not None]
    ver = getattr(config, "DATA_CACHE_VERSION", "1")
    return f"v{ver}:{tier}:{endpoint}?" + "&".join(parts)


def _dict_get(key: str):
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


def _dict_set(key: str, value: object, tier: str) -> None:
    with _lock:
        _store[key] = (time.monotonic() + _ttl_seconds(tier), value)


def _dict_clear() -> int:
    with _lock:
        n = len(_store)
        _store.clear()
        return n


async def _sync_generation() -> None:
    """Nếu generation trên Redis đổi (process khác vừa clear) thì bỏ dict."""
    global _seen_gen, _gen_checked_at
    now = time.monotonic()
    if now - _gen_checked_at < _GEN_CHECK_INTERVAL_SECONDS:
        return
    try:
        ok, value = await redis_client.rget_status(_GEN_KEY)
    except Exception:  # noqa: BLE001 - fail-open
        return
    if not ok:
        return  # không ghi _gen_checked_at: thử lại ở request sau
    _gen_checked_at = now
    if _seen_gen is _UNSET or value != _seen_gen:
        _seen_gen = value
        _dict_clear()


async def get(key: str):
    """Đọc cache: Redis trước, miss/lỗi thì dict trong bộ nhớ."""
    await _sync_generation()
    try:
        ok, raw = await redis_client.rget_status(_DATA_PREFIX + key)
    except Exception:  # noqa: BLE001 - fail-open, đọc dict
        ok, raw = False, None
    if not ok:
        return _dict_get(key)
    # Redis trả lời được: miss là miss — KHÔNG đọc dict (dict worker này có
    # thể còn bản trước ETL vì clear() chạy ở worker khác).
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


async def get_stale(key: str):
    """Đọc bản cache cũ kể cả đã hết TTL (kho stale)."""
    try:
        ok, raw = await redis_client.rget_status(_STALE_PREFIX + key)
    except Exception:  # noqa: BLE001 - fail-open, đọc dict
        ok, raw = False, None
    if ok and raw is not None:
        try:
            return json.loads(raw)
        except (ValueError, TypeError):
            return None
    # Redis miss/xuống: dict worker này có thể còn bản cũ (ghi bởi
    # worker này trước đó) — stale là best-effort nên vẫn dùng được.
    with _lock:
        return _stale_store.get(key)


async def set(key: str, value: object, tier: str) -> None:
    """Ghi cache: dual-write Redis + dict (dict là fallback khi Redis chết)."""
    try:
        raw = json.dumps(value, ensure_ascii=False, default=str)
    except (ValueError, TypeError):
        raw = None
    if raw is not None:
        await redis_client.rset(_DATA_PREFIX + key, raw, ttl=_ttl_seconds(tier))
        await redis_client.rset(
            _STALE_PREFIX + key,
            raw,
            ttl=config.DATA_API_STALE_CACHE_TTL_SECONDS,
        )
    _dict_set(key, value, tier)
    with _lock:
        _stale_store[key] = value


async def clear(include_stale: bool = False) -> int:
    """Xoá cache Data API sau khi dữ liệu nguồn đổi. Trả số mục đã xoá."""
    global _seen_gen, _gen_checked_at
    keep = () if include_stale else (_STALE_PREFIX,)
    redis_ok, n_redis = await redis_client.delete_by_prefix_except(
        _DATA_PREFIX, keep, force=True
    )
    if redis_ok:
        token = str(time.time_ns())
        if await redis_client.rset(_GEN_KEY, token, force=True):
            _seen_gen, _gen_checked_at = token, time.monotonic()
    elif redis_client.enabled():
        logger.warning(
            "Data cache clear: Redis không khả dụng — chỉ xoá bộ nhớ trong "
            "process này; entry cũ trên Redis sống tới hết TTL."
        )
    n_dict = _dict_clear()
    n_stale = 0
    if include_stale:
        with _lock:
            n_stale = len(_stale_store)
            _stale_store.clear()
    logger.info(
        "Data cache clear: redis=%d dict=%d stale_dict=%d (include_stale=%s)",
        n_redis,
        n_dict,
        n_stale,
        include_stale,
    )
    return n_redis + n_dict + n_stale


async def size() -> int:
    """Số mục cache (dict + Redis, best-effort)."""
    with _lock:
        n = len(_store)
    return n + await redis_client.count_by_prefix(_DATA_PREFIX)
