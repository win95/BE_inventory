"""Client Redis dùng chung cho BE (Keycloak cache, rate limit, Data API cache).

Phase 2B: ``redis.asyncio`` — mọi thao tác I/O là ``async def`` (gọi
sync cũ sẽ chặn event loop). Interface giữ nguyên tên/chữ ký trừ
``async``: caller ``await rget/rset/rdelete/delete_by_prefix/
count_by_prefix``; các helper thuần (``key/enabled/available/
note_failure/warn_throttled/set_test_client``) vẫn sync.

- REDIS_URL rỗng (không đặt) → Redis TẮT: mọi thao tác trả None/False,
  caller dùng fallback trong bộ nhớ (hành vi như trước khi có Redis).
- Redis chết → fail-open: thao tác trả None/False + log warning (giới
  hạn 1 dòng/60s/loại thao tác để không spam log), KHÔNG raise.
  Circuit breaker 10s: sau 1 lỗi, 10s tiếp theo bỏ qua luôn không thử
  kết nối (tránh mỗi request trả 0.5s timeout kết nối khi Redis chết).
- Key prefix `awing:be:` gắn ở đây — caller truyền key ngắn
  (vd `kcuser:<sub>`, `rl:<key>`, `data:<cache-key>`).
- Test inject client giả qua `set_test_client()` (stub dict async,
  không cần server thật). Client giả được trả về bất kể REDIS_URL.
  Stub phải có API async tương thích ``redis.asyncio``: ``get/set/
  delete`` awaitable, ``scan_iter`` async generator, ``pipeline``
  trả object có ``execute()`` awaitable.

Redis này là service `redis-be` MỚI trong docker-compose.yml (repo FE),
KHÁC Redis `redis` của FE (Next Data Cache, allkeys-lru): redis-be chạy
`noeviction` vì giữ dữ liệu session/thu hồi, không được xoá.
"""

import logging
import time

from .core import config

logger = logging.getLogger("awing.backend.redis")

_PREFIX = "awing:be:"
_CIRCUIT_OPEN_SECONDS = 10.0
_WARN_MIN_INTERVAL_SECONDS = 60.0

_client = None
_client_url = None
_test_client = None
_test_client_set = False
_circuit_open_until = 0.0
_last_warn: dict[str, float] = {}


def _warn_throttled(kind: str, message: str, *args) -> None:
    """Log warning tối đa 1 lần/60s cho mỗi loại thao tác."""
    now = time.monotonic()
    last = _last_warn.get(kind, 0.0)
    if now - last < _WARN_MIN_INTERVAL_SECONDS:
        return
    _last_warn[kind] = now
    logger.warning(message, *args)


def set_test_client(client) -> None:
    """Inject client giả cho test (None = gỡ, quay lại client thật)."""
    global _test_client, _test_client_set
    _test_client = client
    _test_client_set = client is not None


def reset_test_client() -> None:
    """Gỡ client giả (test dùng để dọn dẹp sau module)."""
    global _test_client, _test_client_set
    _test_client = None
    _test_client_set = False


def enabled() -> bool:
    """Redis có được cấu hình không (REDIS_URL khác rỗng)."""
    return bool(config.REDIS_URL)


def get_client():
    """Client Redis lười (singleton theo URL). None khi Redis tắt."""
    global _client, _client_url
    if _test_client_set:
        return _test_client
    url = config.REDIS_URL or ""
    if not url:
        return None
    if _client is None or _client_url != url:
        import redis.asyncio as redis

        _client = redis.Redis.from_url(
            url,
            socket_connect_timeout=0.5,
            socket_timeout=1.0,
            decode_responses=True,
        )
        _client_url = url
    return _client


def _available() -> bool:
    """Có nên thử gọi Redis không (tắt / circuit đang mở → không)."""
    if _test_client_set:
        return True
    if not enabled():
        return False
    return time.monotonic() >= _circuit_open_until


def _note_failure() -> None:
    """Ghi nhận 1 lỗi Redis → mở circuit 10s (test client không áp dụng)."""
    global _circuit_open_until
    if _test_client_set:
        return
    _circuit_open_until = time.monotonic() + _CIRCUIT_OPEN_SECONDS


def _full_key(key: str) -> str:
    return _PREFIX + key


def key(name: str) -> str:
    """Key đầy đủ với prefix `awing:be:` (cho caller dùng raw client —
    sorted-set rate limit — vì các helper rget/rset đã tự thêm prefix)."""
    return _full_key(name)


def available() -> bool:
    """Public: có nên thử gọi Redis không (bật + circuit đóng)."""
    return _available()


def note_failure() -> None:
    """Public: ghi nhận lỗi Redis từ caller dùng raw client (mở circuit)."""
    _note_failure()


def warn_throttled(kind: str, message: str, *args) -> None:
    """Public: log warning có giới hạn 1 dòng/60s/loại."""
    _warn_throttled(kind, message, *args)


async def rget_status(key: str) -> tuple[bool, str | None]:
    """GET có trạng thái: (ok, value).

    ok=True nghĩa là Redis trả lời được (value None = miss THẬT — caller
    KHÔNG được đọc fallback bộ nhớ, vì fallback có thể còn bản cũ mà
    worker khác đã invalidate). ok=False khi Redis tắt/circuit mở/lỗi →
    caller dùng fallback bộ nhớ."""
    if not _available():
        return False, None
    try:
        client = get_client()
        if client is None:
            return False, None
        return True, await client.get(_full_key(key))
    except Exception as exc:  # noqa: BLE001 - Redis chết thì fail-open
        _note_failure()
        _warn_throttled("get", "Redis GET %s thất bại: %s", key, exc)
        return False, None


async def rget(key: str):
    """GET key (str) hoặc None khi miss/tắt/lỗi (fail-open)."""
    return (await rget_status(key))[1]


async def rset(
    key: str, value: str, ttl: int | None = None, force: bool = False
) -> bool:
    """SET key (str), TTL giây (None = không hết hạn). False khi tắt/lỗi.

    ``force=True`` bỏ qua circuit breaker 10s (vẫn cần Redis được bật) —
    dùng cho thao tác hiếm và quan trọng như đổi generation cache."""
    if not (_available() or (force and enabled())):
        return False
    try:
        await get_client().set(_full_key(key), value, ex=ttl)
        return True
    except Exception as exc:  # noqa: BLE001
        _note_failure()
        _warn_throttled("set", "Redis SET %s thất bại: %s", key, exc)
        return False


async def rdelete(*keys: str) -> int:
    """DEL các key. Trả số key đã xoá (0 khi tắt/lỗi)."""
    if not keys or not _available():
        return 0
    try:
        return int(await get_client().delete(*[_full_key(k) for k in keys]) or 0)
    except Exception as exc:  # noqa: BLE001
        _note_failure()
        _warn_throttled("delete", "Redis DEL thất bại: %s", exc)
        return 0


async def delete_by_prefix(prefix: str) -> int:
    """Xoá hết key theo prefix (SCAN, không dùng KEYS). Trả số key đã xoá."""
    if not _available():
        return 0
    try:
        client = get_client()
        pattern = _full_key(prefix) + "*"
        deleted = 0
        batch: list[str] = []
        async for key in client.scan_iter(match=pattern, count=200):
            batch.append(key)
            if len(batch) >= 500:
                deleted += int(await client.delete(*batch) or 0)
                batch = []
        if batch:
            deleted += int(await client.delete(*batch) or 0)
        return deleted
    except Exception as exc:  # noqa: BLE001
        _note_failure()
        _warn_throttled("scan", "Redis SCAN %s thất bại: %s", prefix, exc)
        return 0


async def count_by_prefix(prefix: str) -> int:
    """Đếm key theo prefix (SCAN). Lỗi → 0 (best-effort)."""
    if not _available():
        return 0
    try:
        client = get_client()
        n = 0
        async for _ in client.scan_iter(match=_full_key(prefix) + "*", count=200):
            n += 1
        return n
    except Exception as exc:  # noqa: BLE001
        _note_failure()
        _warn_throttled("count", "Redis COUNT %s thất bại: %s", prefix, exc)
        return 0


async def delete_by_prefix_except(
    prefix: str, keep_prefixes: tuple[str, ...] = (), force: bool = False
) -> tuple[bool, int]:
    """Xoá key theo ``prefix`` NHƯNG giữ key bắt đầu bằng ``keep_prefixes``.

    SCAN (không KEYS) + UNLINK theo lô 500 (không có UNLINK thì DEL).
    Chỉ chạm key khớp ``awing:be:<prefix>*`` — Redis dùng chung với họ key
    khác (Keycloak cache, rate limit...) nên không bao giờ FLUSHDB.
    Trả ``(ok, số key đã xoá)``; ok=False khi Redis tắt/lỗi (caller log
    warning, không raise). ``force=True`` bỏ qua circuit breaker 10s.
    """
    if not (_available() or (force and enabled())):
        return False, 0
    deleted = 0
    try:
        client = get_client()
        if client is None:
            return False, 0
        keep = tuple(_full_key(k) for k in keep_prefixes)
        remove = getattr(client, "unlink", None) or client.delete
        batch: list[str] = []
        async for key in client.scan_iter(match=_full_key(prefix) + "*", count=200):
            if keep and str(key).startswith(keep):
                continue
            batch.append(key)
            if len(batch) >= 500:
                deleted += int(await remove(*batch) or 0)
                batch = []
        if batch:
            deleted += int(await remove(*batch) or 0)
        return True, deleted
    except Exception as exc:  # noqa: BLE001
        _note_failure()
        _warn_throttled("scan", "Redis SCAN %s thất bại: %s", prefix, exc)
        return False, deleted
