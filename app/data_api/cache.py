"""Cache cho /v1/* (BE 31-35, Docs §8.3; Redis `redis-be` 01/12/2026).

- Backend chính: Redis (service `redis-be` riêng, noeviction). Ghi thì
  dual-write (Redis + dict trong bộ nhớ); đọc Redis trước, miss/lỗi thì
  đọc dict. Redis chết/tắt → dict trong bộ nhớ như trước đây (chỉ có tác
  dụng trên worker này).
- TTL theo tầng: Khách và Lead/Tài khoản đều 1h (mặc định 3600s, đổi
  qua env DATA_API_{GUEST,LEAD}_CACHE_TTL_SECONDS).
- Key LUÔN gồm tier + endpoint + tham số đã chuẩn hóa — Khách không bao
  giờ nhận được response đã cache của Lead (rò rỉ tầng).
- Invalidate: TTL, `DATA_CACHE_VERSION`, và `clear()` — `clear()` được
  `services/acm_sync.run_sync_once` gọi sau mỗi lần sync ACM có ghi dòng
  (worker định kỳ, lần chạy lúc khởi động và CLI `python -m app.sync_acm`).
  `clear()` xoá key `data:*` trên Redis (SCAN + UNLINK, KHÔNG xoá
  `data:stale:*`) + dict trong bộ nhớ, rồi đổi generation `datagen`.
- Generation (`datagen`, key Redis NGOÀI prefix `data:` nên clear() không
  tự xoá nó): mỗi process nhớ giá trị lần cuối đã thấy; `get()` kiểm tra
  (tối đa 1 GET/5s/process) khi Redis trả lời được, đổi → bỏ dict. Nhờ vậy
  CLI (process riêng) sync xong thì dict của pod BE cũng bị bỏ trong ≤5s,
  không còn bản trước sync để dùng khi Redis chập chờn rồi chết.
- Stale-serving (Phase 1.5, khung không phụ thuộc ACM functions):
  `set()` ghi thêm 1 bản vào kho stale (Redis key `data:stale:*` TTL
  `DATA_API_STALE_CACHE_TTL_SECONDS`, mặc định 7 ngày, + dict trong bộ
  nhớ không hết hạn) — bản này là dữ liệu tốt cuối cùng từng ghi.
  Khi truy vấn lỗi kết nối DB, router gọi `get_stale()` và trả bản cũ
  kèm header `X-Awing-Stale: 1` thay vì 503. Cơ chế này không biết
  session đang trỏ DB nào: hôm nay nó bắt lỗi DATABASE_URL, sau khi
  bind /v1 sang ACM (chờ danh sách function) nó bắt lỗi ACM mà không
  cần sửa lại — xem `router._cached_or_query`.
- Giới hạn đã biết: `clear()` lúc Redis chết chỉ xoá được dict (log
  warning, sync không fail); entry cũ trên Redis có thể sống tới hết TTL
  (tối đa 1 TTL = 1h) hoặc tới lần sync có ghi dòng kế tiếp. Request
  đang chạy dở lúc clear có thể ghi lại 1 bản cũ (cửa sổ vài ms), sống
  tối đa 1 TTL. Dữ liệu là số liệu tổng hợp công khai nên chấp nhận được.

Giữ nguyên interface get/set/clear/size/make_key — router không đổi.
"""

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
    """Nếu generation trên Redis đổi (process khác vừa clear) thì bỏ dict.

    Rẻ: tối đa 1 GET mỗi `_GEN_CHECK_INTERVAL_SECONDS` mỗi process. Lần
    thấy đầu tiên cũng bỏ dict (dict có thể ghi lúc Redis chết, trước 1
    lần clear mà process này không thấy). Redis không trả lời → không làm
    gì (không có cách biết, dict vẫn là fallback best-effort).
    """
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
    """Đọc cache: Redis trước, miss/lỗi thì dict trong bộ nhớ.

    Entry đã hết TTL được dict tự pop (trả None) — muốn bản cũ kể cả
    hết TTL thì dùng `get_stale()` (chỉ dùng khi DB lỗi kết nối).
    """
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
    """Đọc bản cache cũ kể cả đã hết TTL (kho stale).

    Redis trước, miss/lỗi thì dict trong bộ nhớ. Chỉ gọi khi truy vấn
    lỗi kết nối DB — bản cũ vẫn hơn 503 (quyết định stale-serving
    2026-12-03). Trả None khi kho stale cũng trống.
    """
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
    """Ghi cache: dual-write Redis + dict (dict là fallback khi Redis chết).

    Đồng thời ghi vào kho stale (bản tốt cuối cùng, TTL riêng 7 ngày) để
    stale-serving dùng khi DB lỗi kết nối.
    """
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
    """Xoá cache Data API sau khi dữ liệu nguồn đổi. Trả số mục đã xoá.

    - Redis: SCAN `data:*` + UNLINK theo lô, TRỪ `data:stale:*` (bản dự
      phòng cho stale-serving khi DB lỗi). Không KEYS/FLUSHDB.
    - Dict trong bộ nhớ của process này: xoá `_store`; `_stale_store` giữ.
    - Đổi generation `datagen` để các process khác (vd pod BE khi CLI chạy)
      bỏ dict của chúng trong ≤5s.
    - Redis tắt/chết: chỉ xoá dict + log warning; KHÔNG raise (sync không
      được fail vì cache).
    ``include_stale=True`` (ops) xoá cả kho stale.
    """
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
