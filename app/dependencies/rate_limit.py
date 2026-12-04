"""Dependency rate-limit (wave 1A): bọc ``rate_limit.limited``.

Trả 429 ``RATE_LIMITED`` (envelope lỗi thống nhất) khi key đã vượt giới
hạn trong cửa sổ, ngược lại ``None`` — cùng contract với ``_rate_limit``
cũ ở data_api/router.py. Mọi router đã chuyển sang dependency này ở
wave 3 (message 429 gốc từng endpoint giữ nguyên qua tham số ``message``).
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi.responses import JSONResponse

from .. import rate_limit as _rate_limit_impl
from ..core.errors import error_response


async def check_rate_limit(
    key: str,
    limit: int,
    window_seconds: int = 60,
    message: str = "Gửi quá nhanh, thử lại sau 1 phút.",
) -> JSONResponse | None:
    """429 khi key vượt giới hạn; None và ghi nhận 1 lượt khi chưa vượt.

    ``message`` giữ message 429 gốc của từng endpoint (vd "Thử quá
    nhanh...", "Đăng nhập quá nhanh...") — contract, không thống nhất
    thành một message chung.
    """
    if await _rate_limit_impl.limited(key, limit, window_seconds):
        return error_response(429, "RATE_LIMITED", message)
    return None


def rate_limit_dependency(
    key: str,
    limit: int,
    window_seconds: int = 60,
    message: str = "Gửi quá nhanh, thử lại sau 1 phút.",
) -> Callable[[], JSONResponse | None]:
    """Factory trả dependency FastAPI (dùng với ``Depends(...)``).

    Key/limit cố định lúc tạo dependency; key động theo danh tính
    (IP/lead/user) thì handler tự gọi ``check_rate_limit`` với key đã tính.
    """

    async def _dependency() -> JSONResponse | None:
        return await check_rate_limit(key, limit, window_seconds, message)

    return _dependency
