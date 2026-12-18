"""Rate limit trong bộ nhớ cho các POST công khai."""

import ipaddress
import logging
import secrets
import time

from fastapi import Request

from . import redis_client
from .core import config

logger = logging.getLogger("awing.backend.rate_limit")

_buckets: dict[str, list[float]] = {}
_MAX_BUCKETS = 10_000


def _trusted_proxy_networks() -> list:
    """Danh sách mạng proxy tin cậy từ config.TRUSTED_PROXY_CIDRS."""
    networks = []
    for raw in (config.TRUSTED_PROXY_CIDRS or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            networks.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            continue
    return networks


def _peer_is_trusted_proxy(request: Request) -> bool:
    """Peer trực tiếp có phải proxy tin cậy không (được phép đặt XFF)."""
    if request.client is None:
        return False
    peer = request.client.host or ""
    if peer == "testclient":
        return True
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(peer_ip in net for net in _trusted_proxy_networks())


def _trusted_proxy_hops() -> int:
    """Số proxy tin cậy đứng trước BE (env TRUSTED_PROXY_HOPS)."""
    return config.TRUSTED_PROXY_HOPS


def client_ip(request: Request) -> str:
    """IP client thật: XFF chỉ khi peer là proxy tin cậy (BE 40c fix M5),"""
    if _peer_is_trusted_proxy(request):
        xff = request.headers.get("x-forwarded-for")
        if xff:
            chain = [part.strip() for part in xff.split(",") if part.strip()]
            if chain:
                hops = _trusted_proxy_hops()
                picked = chain[0] if hops == 0 else chain[max(0, len(chain) - hops)]
                try:
                    return str(ipaddress.ip_address(picked))
                except ValueError:
                    pass  # rác trong XFF → dùng IP peer, không đưa vào key
    if request.client is None:
        return "unknown"
    return request.client.host or "unknown"


def email_key(email: str) -> str:
    return "email:" + email.strip().lower()


def ip_key(request: Request) -> str:
    return "ip:" + client_ip(request)


def login_key(email: str, request: Request) -> str:
    """Key rate limit đăng nhập (M5): email + IP — attacker biết 1 email"""
    return f"login:{email.strip().lower()}:{client_ip(request)}"


async def _redis_limited(key: str, limit: int, window_seconds: int) -> bool | None:
    """Rate limit bằng Redis sorted-set (chia sẻ giữa các worker)."""
    if not redis_client.available():
        return None
    rkey = redis_client.key(f"rl:{key}")
    now = time.time()
    member = f"{now}:{secrets.token_hex(4)}"
    try:
        client = redis_client.get_client()
        if client is None:
            return None
        pipe = client.pipeline(transaction=True)
        pipe.zremrangebyscore(rkey, 0, now - window_seconds)
        pipe.zcard(rkey)
        _, count = await pipe.execute()
        if count >= limit:
            return True
        pipe = client.pipeline(transaction=True)
        pipe.zadd(rkey, {member: now})
        pipe.expire(rkey, window_seconds)
        await pipe.execute()
        return False
    except Exception as exc:  # noqa: BLE001 - Redis chết/thiếu lib thì fallback dict
        # Mở circuit + log có giới hạn (như redis_client) — Redis chết
        # không làm mỗi request chờ timeout kết nối, không spam log.
        redis_client.note_failure()
        redis_client.warn_throttled(
            "ratelimit", "Rate limit Redis thất bại, dùng dict trong bộ nhớ: %s", exc
        )
        return None


async def limited(key: str, limit: int, window_seconds: int = 60) -> bool:
    """True khi key đã vượt giới hạn trong cửa sổ; False và ghi nhận 1 lượt."""
    verdict = await _redis_limited(key, limit, window_seconds)
    if verdict is not None:
        return verdict
    now = time.monotonic()
    # Dọn bucket hết hạn (lazy) để dict không tăng vô hạn theo thời gian.
    if len(_buckets) > _MAX_BUCKETS:
        cutoff = now - window_seconds
        for k in [k for k, v in _buckets.items() if not v or v[-1] < cutoff]:
            _buckets.pop(k, None)
    bucket = [t for t in _buckets.get(key, []) if now - t < window_seconds]
    if len(bucket) >= limit:
        _buckets[key] = bucket
        return True
    bucket.append(now)
    _buckets[key] = bucket
    return False
