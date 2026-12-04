"""Helper dùng chung cho package routers/me (wave 3B).

Tách từ routers/me.py — giữ nguyên logic + thứ tự, chỉ đổi nguồn đọc
sang repositories (Session từ session, dict kiểu native: datetime
thay vì chuỗi ISO của PgRow cũ — FastAPI serialize ra ISO như trước).
"""

import datetime
import json
import logging

import jwt
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from ... import keycloak_admin
from ...core import config
from ...dependencies.auth import Identity
from ...keycloak_admin import KeycloakUnavailable
from ...repositories import grants as grants_repo
from ...repositories import leads as leads_repo

logger = logging.getLogger("awing.backend.me")

_PAGE_LIMIT_MAX = 100
_EXPORT_LIST_CAP = 1000


async def _lead_for_identity(session: AsyncSession, identity: Identity):
    """Lead đã link với tài khoản này (theo converted_keycloak_sub).

    BE 40c fix (Minor 8): KHÔNG còn fallback "lead mới nhất cùng email"
    — fallback đó có thể gắn nhầm lead row không liên quan (PATCH mirror
    + CRM update sang lead của người khác; create_view ghi lead_id lạ).
    Tài khoản chỉ-OIDC (không có lead) → None, caller phải chịu được.
    """
    return await leads_repo.get_by_converted_sub(session, identity.keycloak_sub)


async def _kc_user(identity: Identity) -> dict | None:
    """User Keycloak (best-effort): Keycloak lỗi thì trả None để hồ sơ
    fallback sang lead mirror — đọc hồ sơ không được fail vì KC lag."""
    try:
        return await keycloak_admin.get_user(identity.keycloak_sub)
    except KeycloakUnavailable:
        logger.warning(
            "GET /v1/me: không đọc được Keycloak user %s, dùng lead mirror",
            identity.keycloak_sub,
        )
        return None


def _attr(attrs: dict | None, key: str):
    """Giá trị đầu tiên của 1 Keycloak attribute (list[str])."""
    if not attrs:
        return None
    values = attrs.get(key)
    if isinstance(values, list):
        return values[0] if values else None
    return values


async def _profile(
    session: AsyncSession,
    identity: Identity,
    account_type: str = "prospect",
) -> dict:
    """Hồ sơ: Keycloak attributes là nguồn thật; trường liên hệ chưa có
    trên Keycloak thì fallback từ lead đã link. account_type lấy từ claim
    trong BE JWT (caller truyền vào)."""
    email_norm = (identity.email or "").strip().lower()
    kc = await _kc_user(identity)
    attrs = (kc or {}).get("attributes") or {}
    lead = await _lead_for_identity(session, identity)
    grants = await grants_repo.list_by_email(session, email_norm)
    try:
        if attrs.get("regions"):
            raw_regions = attrs["regions"]
            regions = list(raw_regions) if isinstance(raw_regions, list) else [raw_regions]
        else:
            regions = json.loads((lead["regions"] if lead else None) or "[]")
    except (ValueError, TypeError):
        regions = []
    if isinstance(regions, str):
        regions = [regions]
    created_at = None
    if kc is not None and kc.get("createdTimestamp"):
        created_at = datetime.datetime.fromtimestamp(
            kc["createdTimestamp"] / 1000, datetime.UTC
        ).isoformat()
    elif lead is not None:
        created_at = lead["created_at"]
    # Minor 5: Keycloak không đọc được (kc is None) thì emailVerified
    # là None (không rõ) — KHÔNG lấy từ lead["verified"]: OTP-verified
    # (lead đã xác thực email qua OTP) không đồng nghĩa đã click link
    # kích hoạt tài khoản. Trả True sai sẽ làm FE tưởng tài khoản đã
    # kích hoạt trong khi chưa.
    email_verified = bool(kc.get("emailVerified")) if kc is not None else None
    status = "active"
    if kc is not None and not kc.get("enabled", True):
        status = "deleted"
    return {
        "id": identity.keycloak_sub,
        "email": email_norm,
        "name": (kc or {}).get("firstName")
        or (kc or {}).get("username")
        or (lead["name"] if lead else None),
        "picture": _attr(attrs, "picture"),
        "phone": _attr(attrs, "phone") or (lead["phone"] if lead else None),
        "company": _attr(attrs, "company") or (lead["company"] if lead else None),
        "industry": _attr(attrs, "industry")
        or (lead["industry"] if lead else None),
        "brand": _attr(attrs, "brand") or (lead["brand"] if lead else None),
        "regions": regions,
        "notes": _attr(attrs, "notes") or (lead["notes"] if lead else None),
        "authProvider": "keycloak",
        "accountType": account_type,
        "emailVerified": email_verified,
        "status": status,
        "leadId": lead["id"] if lead else None,
        "createdAt": created_at,
        "lastLoginAt": None,  # BE 40c: BE không còn theo dõi last login (Keycloak giữ)
        "lead": (
            {
                "id": lead["id"],
                "verified": bool(lead["verified"]),
                "convertedAt": lead["converted_at"],
            }
            if lead
            else None
        ),
        "grants": [
            {
                "dimension": g["dimension"],
                "value": g["value"],
                "source": g["source"],
                "grantedAt": g["granted_at"],
            }
            for g in grants
        ],
        "identities": (
            [
                {
                    "provider": "keycloak",
                    "createdAt": created_at,
                }
            ]
            if kc is not None
            else []
        ),
    }


def _page(limit: int, offset: int) -> tuple[int, int]:
    return max(1, min(_PAGE_LIMIT_MAX, limit)), max(0, offset)


def _account_type_from_request(request: Request) -> str:
    """account_type từ claim trong BE JWT (đã xác thực ở require_account
    nên ở đây chỉ giải mã lại để lấy claim, không xác thực lại)."""
    try:
        auth = request.headers.get("Authorization", "")
        payload = jwt.decode(auth[7:], config.JWT_SECRET, algorithms=["HS256"])
        return payload.get("account_type") or "prospect"
    except Exception:  # noqa: BLE001
        return "prospect"
