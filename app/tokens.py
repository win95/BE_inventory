"""Phát hành JWT của backend cho tài khoản (R2-3, BE 39-40; BE 40c)."""

import datetime
import uuid

import jwt

from .core import config
from .core.constants import JWT_ALGORITHM

# TTL JWT user giữ hardcode 24h (plan D-7) — không đọc env, không đổi
# hành vi.
JWT_EXPIRE_HOURS = 24


def issue_user_token(user_sub: str, email: str, account_type: str = "prospect") -> str:
    """JWT tài khoản 24h (BE 39-40; BE 40c: sub = Keycloak sub, chuỗi UUID)."""
    now = datetime.datetime.now(datetime.UTC)
    return jwt.encode(
        {
            "type": "user",
            "sub": str(user_sub),
            "email": email,
            "account_type": account_type,
            "jti": uuid.uuid4().hex,
            "iat": now,
            "exp": now + datetime.timedelta(hours=JWT_EXPIRE_HOURS),
        },
        config.JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )


def issue_lead_token(lead_id: int) -> str:
    """JWT lead (dời nguyên từ routers/leads.py `_issue_lead_token`, wave 3C)."""
    now = datetime.datetime.now(datetime.UTC)
    return jwt.encode(
        {
            "type": "lead",
            "lead_id": lead_id,
            # jti (Redis `redis-be`, 01/12/2026): id duy nhất để thu hồi
            # qua denylist như JWT user (logout/DELETE). Token cũ không
            # có jti thì check denylist bỏ qua.
            "jti": uuid.uuid4().hex,
            "exp": now
            + datetime.timedelta(minutes=config.LEAD_TOKEN_EXPIRE_MINUTES),
        },
        config.JWT_SECRET,
        algorithm=JWT_ALGORITHM,
    )
