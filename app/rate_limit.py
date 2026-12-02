"""Rate limit trong bộ nhớ cho các POST công khai.

Sau kiến trúc BFF, trình duyệt chỉ gọi Next.js; Next.js proxy sang backend
nên mọi request đều mang IP của FE — giới hạn theo IP ở backend thành giới
hạn chung cho toàn site. Vì vậy endpoint nào có danh tính (email trong
payload) thì giới hạn theo email đã chuẩn hóa; endpoint không danh
tính (vd Data API khách) giới hạn theo IP (lúc này là giới hạn chung qua proxy).
X-Forwarded-For chỉ được tin khi peer trực tiếp nằm trong
TRUSTED_PROXY_CIDRS (BE 40c fix M5) — chống spoof IP để né rate limit.
Mục được chọn theo TRUSTED_PROXY_HOPS (0 = mục đầu, như cũ; N = mục thứ N
từ phải — production sau Caddy đặt 1).
"""

import ipaddress
import logging
import os
import secrets
import time

from fastapi import Request

from . import config, redis_client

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
    """Peer trực tiếp có phải proxy tin cậy không (được phép đặt XFF).

    Peer "testclient" là Starlette TestClient (chỉ trong test — không có
    peer mạng thật nên không thể spoof XFF qua mạng); production peer
    luôn là IP thật và phải nằm trong TRUSTED_PROXY_CIDRS.
    """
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
    """Số proxy tin cậy đứng trước BE (env TRUSTED_PROXY_HOPS).

    0 (mặc định, giữ hành vi local cũ) = lấy mục ĐẦU của XFF.
    N >= 1 (production sau Caddy) = lấy mục thứ N đếm từ PHẢI — mục do
    proxy tin cậy gần nhất ghi; mọi mục bên trái do client tự khai bị bỏ,
    nên client không giả IP để né rate limit được.
    """
    try:
        n = int(os.environ.get("TRUSTED_PROXY_HOPS", "0"))
    except ValueError:
        return 0
    return n if n >= 0 else 0


def client_ip(request: Request) -> str:
    """IP client thật: XFF chỉ khi peer là proxy tin cậy (BE 40c fix M5),
    chọn mục theo TRUSTED_PROXY_HOPS; còn lại dùng IP peer trực tiếp."""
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
    """Key rate limit đăng nhập (M5): email + IP — attacker biết 1 email
    chỉ thử được 5 mật khẩu/phút từ 1 IP, và không spray nhiều tài khoản
    song song từ cùng 1 IP mà không chạm trần."""
    return f"login:{email.strip().lower()}:{client_ip(request)}"


def _redis_limited(key: str, limit: int, window_seconds: int) -> bool | None:
    """Rate limit bằng Redis sorted-set (chia sẻ giữa các worker).

    Trả True/False khi Redis xử lý được; None khi Redis tắt/lỗi (caller
    fallback sang dict trong bộ nhớ). Dùng wall-clock (time.time()) làm
    score — time.monotonic() khác nhau giữa các process nên không dùng
    được cho sorted-set chia sẻ. Member duy nhất mỗi lượt (now + random)
    để 2 lượt cùng thời điểm không ghi đè nhau.
    Hai pipeline riêng (đếm rồi ghi) nên có race nhỏ: 2 request đồng thời
    đều thấy chưa đủ lượt thì cả hai đều qua (thừa tối đa 1 lượt) — chấp
    nhận được, giống bản dict trước đây."""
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
        _, count = pipe.execute()
        if count >= limit:
            return True
        pipe = client.pipeline(transaction=True)
        pipe.zadd(rkey, {member: now})
        pipe.expire(rkey, window_seconds)
        pipe.execute()
        return False
    except Exception as exc:  # noqa: BLE001 - Redis chết/thiếu lib thì fallback dict
        # Mở circuit + log có giới hạn (như redis_client) — Redis chết
        # không làm mỗi request chờ timeout kết nối, không spam log.
        redis_client.note_failure()
        redis_client.warn_throttled(
            "ratelimit", "Rate limit Redis thất bại, dùng dict trong bộ nhớ: %s", exc
        )
        return None


def limited(key: str, limit: int, window_seconds: int = 60) -> bool:
    """True khi key đã vượt giới hạn trong cửa sổ; False và ghi nhận 1 lượt.

    Redis (sorted-set) trước khi có thể; Redis tắt/lỗi thì dict trong bộ
    nhớ như trước đây (chỉ có tác dụng trên worker này)."""
    verdict = _redis_limited(key, limit, window_seconds)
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
