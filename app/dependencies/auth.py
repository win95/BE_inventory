"""Dependencies xác thực/phiên (wave 1A).

Dời từ ``data_api/tiers.py`` (``Identity``, ``resolve_identity``) và
``routers/me.py`` (``require_account``) và ``routers/leads.py``
(``check_lead_token``) — giữ nguyên chữ ký + logic, chỉ đổi import path.
Router đã chuyển sang Depends mới ở wave 3; các file cũ (shim) đã xóa
ở wave 3C.

- ``get_session``: session DB app (DATABASE_URL), Phase 2A là
  ``AsyncSession`` qua ``db.get_app_session`` (AsyncSession chỉ còn là
  vỏ compat cho resolve_identity/require_account — Wave 2B xóa).
- ``get_acm_session``: session đọc cho API v1 (ACMBASE_URL, read-only).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

import jwt
from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from .. import db, kc_cache
from ..core import config
from ..core.constants import JWT_ALGORITHM
from ..core.errors import error_response
from ..core.exceptions import InvalidTokenError
from ..repositories import deleted_accounts as deleted_accounts_repo
from ..repositories import leads as leads_repo
from ..repositories import provinces as provinces_repo
from .rate_limit import check_rate_limit

logger = logging.getLogger("awing.backend.dependencies.auth")


@dataclass
class Identity:
    """Danh tính đã xác thực cho một request /v1/*."""

    tier: str = "guest"  # 'guest' | 'lead' | 'account'
    lead_id: int | None = None
    # BE 40c: Keycloak sub (UUID, chuỗi) của tài khoản — BE không lưu
    # user nên không còn id số nội bộ. Mọi bảng BE key bằng email.
    keycloak_sub: str | None = None
    email: str | None = None
    industry: str | None = None  # lead.industry (Lead+Ngành khi có)
    regions: list[str] = field(default_factory=list)  # province code đã resolve
    # Redis `redis-be` (01/12/2026): id duy nhất của JWT + thời gian hết
    # hạn (epoch giây) — để check denylist (logout/DELETE) trong
    # resolve_identity. Token cũ không có jti → None, check bỏ qua.
    jti: str | None = None
    exp: int | None = None

    @property
    def is_lead_industry(self) -> bool:
        return self.tier == "lead" and bool(self.industry)

    @property
    def is_lead_region(self) -> bool:
        return self.tier == "lead" and bool(self.regions)

    @property
    def rate_key(self) -> str:
        if self.tier == "lead" and self.lead_id is not None:
            return f"lead:{self.lead_id}"
        if self.tier == "account" and self.email:
            return f"user:{self.email.strip().lower()}"
        return "guest"

    @property
    def owner_key(self) -> str:
        """Key sở hữu job xuất file + hạn mức ngày."""
        if self.tier == "lead" and self.lead_id is not None:
            return f"lead:{self.lead_id}"
        return (self.email or "").strip().lower()


def deny(reason: str, **ctx: object) -> None:
    """Ghi log mọi lần từ chối/clamp để đối soát (khung §0.2)."""
    logger.warning("[DATA_API_DENY] %s | %s", reason, json.dumps(ctx, ensure_ascii=False))


def _decode_token(request: Request) -> dict | None:
    """Giải mã Bearer JWT, trả payload dict; không header -> None (guest)."""
    auth = request.headers.get("Authorization", "")
    if not auth:
        return None
    if not auth.startswith("Bearer "):
        raise InvalidTokenError("Authorization header phải có dạng 'Bearer <token>'.")
    try:
        return jwt.decode(auth[7:], config.JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except Exception as exc:
        raise InvalidTokenError(f"Token không hợp lệ: {exc}") from exc


async def resolve_identity(
    request: Request,
    session: AsyncSession,
    check_tombstone: bool = True,
    check_revoked: bool = True,
) -> Identity:
    """Token -> Identity. Không header = guest. Token sai = 401.

    BE 40c fix (M1): token của tài khoản đã xoá (tombstone
    `deleted_accounts`) bị từ chối ngay ở đây, nên mọi endpoint /v1/*
    đều 401 với token cũ — không chỉ /v1/me. Lead tier kiểm tra theo
    email (phòng thủ sâu: token lead cũ có thể còn hạn dù email đã xoá).
    `check_tombstone=False` chỉ dùng cho chính handler DELETE /v1/me
    (retry dọn dẹp idempotent — xem me.delete_me).

    Redis `redis-be` (01/12/2026): token đã thu hồi (logout, DELETE —
    denylist `revoked:<jti>`) bị từ chối ngay ở đây, kể cả khi chưa hết
    hạn. Token không có `jti` (phát trước khi có jti) thì check bỏ qua.
    Tài khoản bị disable trên Keycloak thì 401 khi profile đã có trong
    cache (enabled=false); chưa có trong cache thì cho qua (fail-open,
    không gọi Keycloak chỉ để kiểm tra cờ này)."""
    payload = _decode_token(request)
    if payload is None:
        return Identity(tier="guest")
    jti = payload.get("jti")
    exp = payload.get("exp")
    if check_revoked and jti and await kc_cache.is_revoked(jti):
        deny("token_revoked", jti=jti)
        raise InvalidTokenError("Token đã thu hồi (đăng xuất hoặc xoá tài khoản).")
    token_type = payload.get("type")
    if token_type == "lead":
        lead_id = payload.get("lead_id")
        lead = await leads_repo.get_by_id(session, lead_id)
        if lead is None:
            raise InvalidTokenError("Lead trong token không tồn tại.")
        if check_tombstone and await deleted_accounts_repo.is_email_deleted(
            session, lead["email"] or ""
        ):
            deny("lead_email_deleted", lead_id=lead_id)
            raise InvalidTokenError("Email của lead này đã xoá tài khoản.")
        regions: list[str] = []
        try:
            raw_regions = json.loads(lead["regions"] or "[]")
        except (ValueError, TypeError):
            raw_regions = []
        for raw in raw_regions or []:
            code = await provinces_repo.resolve_province(session, str(raw))
            if code:
                regions.append(code)
            else:
                logger.warning(
                    "[DATA_API] lead #%s có region không map được: %r", lead_id, raw
                )
        return Identity(
            tier="lead",
            lead_id=lead["id"],
            email=lead["email"],
            industry=(lead["industry"] or None),
            regions=sorted(set(regions)),
            jti=jti,
            exp=exp,
        )
    if token_type == "user":
        # BE 40c: JWT user có type="user" + sub là Keycloak sub (UUID) +
        # email + account_type. Tier suy từ claim trong JWT, KHÔNG lookup
        # DB/Keycloak (BE không lưu user). Token cũ không có claim type
        # (JWT Google R1, sub = google_sub) KHÔNG còn được chấp nhận —
        # Google flow của BE đã xoá ở BE 40c, token 24h cũ cũng đã hết hạn.
        sub = str(payload.get("sub") or "")
        email = (payload.get("email") or "").strip().lower()
        if not sub or not email:
            raise InvalidTokenError("Token tài khoản thiếu sub/email.")
        if check_tombstone and await deleted_accounts_repo.is_sub_deleted(session, sub):
            deny("account_deleted", keycloak_sub=sub)
            raise InvalidTokenError("Tài khoản đã xoá.")
        if await kc_cache.profile_enabled(sub) is False:
            deny("account_disabled", keycloak_sub=sub)
            raise InvalidTokenError("Tài khoản đã bị vô hiệu hoá trên Keycloak.")
        return Identity(tier="account", keycloak_sub=sub, email=email, jti=jti, exp=exp)
    raise InvalidTokenError("Token không rõ loại (thiếu type/sub).")


async def require_account(
    request: Request,
    session: AsyncSession,
    allow_tombstone: bool = False,
) -> tuple[Identity | None, JSONResponse | None]:
    """Trả (identity, None) khi là tài khoản hợp lệ; (None, response lỗi)
    khi không. Lead token → 403 (không vào được /account — phải đăng ký
    xong mới có user token, kiến trúc §7). Tài khoản đã xoá (tombstone
    deleted_accounts) → 401.

    `allow_tombstone=True` chỉ dùng cho chính handler DELETE /v1/me
    (BE 40c fix M3): token của user đã có tombstone vẫn được vào để
    dọn dẹp idempotent khi lần xoá trước dở dang (BE đã ẩn danh nhưng
    xoá Keycloak chưa xong). Các endpoint /v1/me/* khác vẫn 401."""
    try:
        identity = await resolve_identity(request, session, check_tombstone=not allow_tombstone)
    except InvalidTokenError as exc:
        return None, error_response(401, "INVALID_TOKEN", str(exc))
    if identity.tier != "account" or not identity.keycloak_sub or not identity.email:
        if identity.tier == "lead":
            return None, error_response(
                403,
                "FORBIDDEN",
                "Cần tài khoản người dùng — token lead không vào được /account.",
            )
        return None, error_response(401, "INVALID_TOKEN", "Cần đăng nhập bằng tài khoản.")
    if not allow_tombstone and await deleted_accounts_repo.is_sub_deleted(
        session, identity.keycloak_sub
    ):
        return None, error_response(401, "INVALID_TOKEN", "Tài khoản đã xoá.")
    if request.method == "GET" and (
        resp := await check_rate_limit(
            f"me-get:user:{identity.keycloak_sub}",
            config.ME_GET_RATE_LIMIT_PER_MINUTE,
            message="Đọc hồ sơ quá nhanh, thử lại sau 1 phút.",
        )
    ):
        # Giới hạn đọc hồ sơ 5/phút/user — chỉ GET /v1/me* đi qua đây;
        # POST/PATCH/DELETE không bị giới hạn này.
        return None, resp
    return identity, None


def check_lead_token(request: Request, lead_id: int) -> bool:
    """Bearer lead token có đúng lead_id này không.

    Dời từ routers/leads.py `_check_lead_token`: KHÔNG kiểm tra
    denylist/tombstone (giữ nguyên) — token sai/hết hạn đều từ chối.
    """
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return False
    try:
        data = jwt.decode(auth[7:], config.JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except Exception:  # noqa: BLE001 - token sai/hết hạn đều từ chối
        return False
    return data.get("type") == "lead" and data.get("lead_id") == lead_id


async def get_session() -> AsyncIterator[AsyncSession]:
    """Session DB app (DATABASE_URL) — Phase 2A: AsyncSession.

    Routers vẫn annotate ``session: AsyncSession`` (Wave 2B sửa annotation
    + ``await`` khi chuyển routers sang async).
    """
    async for session in db.get_app_session():
        yield session


_acm_fallback_logged = False


async def get_acm_session() -> AsyncIterator[AsyncSession]:
    """Session đọc cho API v1 (ACM, read-only).

    DECIDED (tran 2026-12-03 23:25): ACMBASE_URL chưa set -> fallback dùng
    chung app engine (DATABASE_URL) — biến tùy chọn, không fail-closed.
    ACM là read-only nên đường ghi của /v1 (data_access_log, bản ghi
    export) vẫn ở lại DATABASE_URL. Stale-serving khi mất kết nối ACM là
    việc của cache layer (Phase 1.5/2), không ở đây.
    Wave 1A CHƯA rewire router nào sang dependency này — mọi thứ vẫn chạy
    trên DATABASE_URL cho tới khi bind repo /v1 sang ACM.

    Engine duy nhất sống ở ``db``/``pg_conn`` (D-12) — hàm này chỉ log
    fallback 1 lần rồi delegate, không tự tạo engine.
    """
    global _acm_fallback_logged
    if not db.acm_url_configured() and not _acm_fallback_logged:
        _acm_fallback_logged = True
        logger.info(
            "ACMBASE_URL chưa set — API v1 đọc fallback từ DATABASE_URL "
            "(DECIDED 2026-12-03 23:25)."
        )
    async for session in db.get_acm_session():
        yield session
