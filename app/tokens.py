"""Phát hành JWT của backend cho tài khoản (R2-3, BE 39-40; BE 40c).

JWT user mới LUÔN có claim `type: "user"` + `sub` là Keycloak sub (UUID,
dạng chuỗi) của tài khoản — BE không lưu user nữa nên không còn id số
nội bộ. `tiers.resolve_identity` chỉ tin các claim trong JWT này, không
lookup DB/Keycloak.
"""

import datetime

import jwt

from . import config


def issue_user_token(user_sub: str, email: str, account_type: str = "prospect") -> str:
    """JWT tài khoản 24h (BE 39-40; BE 40c: sub = Keycloak sub, chuỗi UUID).

    PyJWT yêu cầu `sub` là chuỗi — Keycloak sub vốn đã là chuỗi nên giữ
    nguyên, không ép kiểu gì thêm.
    """
    now = datetime.datetime.now(datetime.timezone.utc)
    return jwt.encode(
        {
            "type": "user",
            "sub": str(user_sub),
            "email": email,
            "account_type": account_type,
            "iat": now,
            "exp": now + datetime.timedelta(hours=config.JWT_EXPIRE_HOURS),
        },
        config.JWT_SECRET,
        algorithm="HS256",
    )
