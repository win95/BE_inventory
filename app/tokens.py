"""Phát hành JWT của backend cho tài khoản (R2-3, BE 39-40).

JWT user mới LUÔN có claim `type: "user"` + `sub` là id số của bảng users
(khác JWT Google R1: `sub` là google_sub, không có claim `type` — giữ
nguyên để tương thích ngược, tiers.resolve_identity xử lý cả hai dạng).
"""

import datetime

import jwt

from . import config


def issue_user_token(user_id: int, email: str, account_type: str = "prospect") -> str:
    """JWT tài khoản 24h (BE 39-40). PyJWT yêu cầu `sub` là chuỗi nên
    ép str(user_id) ở đây; tiers.resolve_identity int() lại khi đọc."""
    now = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode(
        {
            "type": "user",
            "sub": str(user_id),
            "email": email,
            "account_type": account_type,
            "iat": now,
            "exp": now + datetime.timedelta(hours=config.JWT_EXPIRE_HOURS),
        },
        config.JWT_SECRET,
        algorithm="HS256",
    )
