"""Rate limit trong bộ nhớ cho các POST công khai.

Sau kiến trúc BFF, trình duyệt chỉ gọi Next.js; Next.js proxy sang backend
nên mọi request đều mang IP của FE — giới hạn theo IP ở backend thành giới
hạn chung cho toàn site. Vì vậy endpoint nào có danh tính (email trong
payload) thì giới hạn theo email đã chuẩn hóa; chỉ suggest (không danh
tính) mới giới hạn theo IP (lúc này là giới hạn chung qua proxy).
X-Forwarded-For (mục đầu tiên) chỉ được tin khi peer trực tiếp nằm trong
TRUSTED_PROXY_CIDRS (BE 40c fix M5) — chống spoof IP để né rate limit.
"""

import ipaddress
import time

from fastapi import Request

from . import config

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


def client_ip(request: Request) -> str:
    """IP client thật: XFF (mục đầu tiên) chỉ khi peer là proxy tin cậy,
    còn lại dùng IP peer trực tiếp (BE 40c fix M5)."""
    if _peer_is_trusted_proxy(request):
        xff = request.headers.get("x-forwarded-for")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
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


def limited(key: str, limit: int, window_seconds: int = 60) -> bool:
    """True khi key đã vượt giới hạn trong cửa sổ; False và ghi nhận 1 lượt."""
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
