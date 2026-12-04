"""Xác minh Turnstile (BE 11, LEAD-01).

Chưa có TURNSTILE_SECRET (quyết định #4 chưa chốt) thì chạy chế độ giả
lập: chấp nhận mọi token (kể cả null) và ghi log — form không bị chặn.
Khi có secret thì gọi siteverify thật của Cloudflare; token sai/mất thì
từ chối.

Phase 2B: async — siteverify qua ``httpx.AsyncClient`` (timeout 10s giữ
nguyên), không còn ``urllib`` chặn event loop.
"""

import logging

import httpx

from .core import config
from .core.constants import TURNSTILE_SITEVERIFY_URL, URLLIB_TIMEOUT_SECONDS

logger = logging.getLogger("awing.turnstile")


async def verify_turnstile_token(token: str | None, remote_ip: str | None = None) -> bool:
    if not config.TURNSTILE_SECRET:
        logger.info(
            "Turnstile: chưa cấu hình secret — chế độ giả lập, chấp nhận "
            "(token có: %s)",
            bool(token),
        )
        return True
    if not token:
        return False
    body = {
        "secret": config.TURNSTILE_SECRET,
        "response": token,
        **({"remoteip": remote_ip} if remote_ip else {}),
    }
    try:
        async with httpx.AsyncClient(timeout=URLLIB_TIMEOUT_SECONDS, trust_env=False) as client:
            resp = await client.post(TURNSTILE_SITEVERIFY_URL, json=body)
        result = resp.json()
        return bool(result.get("success"))
    except Exception:
        logger.exception("Turnstile: siteverify lỗi")
        return False
