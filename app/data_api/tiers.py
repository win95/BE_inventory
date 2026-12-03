"""Xác thực tầng từ token ở SERVER (khung §0.2, BE 36).

Quy tắc bắt buộc:
- Tier suy ra từ token (guest / lead token / user JWT), KHÔNG BAO GIỜ lấy
  từ param client (không có param `tier=` nào được tin).
- Quyền kiểm tra ở server TRƯỚC KHI truy vấn dữ liệu (router gọi
  authorize_* trước khi gọi queries).
- Mọi lần từ chối (403/clamp) ghi log [DATA_API_DENY] để đối soát.
"""

import json
import logging
import sqlite3
from dataclasses import dataclass, field

import jwt
from fastapi import Request

from .. import config, kc_cache
from . import labels, policy

logger = logging.getLogger("awing.data_api.tiers")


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


def deny(reason: str, **ctx) -> None:
    """Ghi log mọi lần từ chối/clamp để đối soát (khung §0.2)."""
    logger.warning("[DATA_API_DENY] %s | %s", reason, json.dumps(ctx, ensure_ascii=False))


class InvalidTokenError(Exception):
    pass


def _decode_token(request: Request) -> dict | None:
    """Giải mã Bearer JWT, trả payload dict; không header -> None (guest)."""
    auth = request.headers.get("Authorization", "")
    if not auth:
        return None
    if not auth.startswith("Bearer "):
        raise InvalidTokenError("Authorization header phải có dạng 'Bearer <token>'.")
    try:
        return jwt.decode(auth[7:], config.JWT_SECRET, algorithms=["HS256"])
    except Exception as exc:  # noqa: BLE001 - token sai/hết hạn đều 401
        raise InvalidTokenError(f"Token không hợp lệ: {exc}") from exc


def _is_email_deleted(conn: sqlite3.Connection, email: str) -> bool:
    """Email có trong tombstone `deleted_accounts` không (xoá là cuối cùng)."""
    return (
        conn.execute(
            "SELECT 1 FROM deleted_accounts WHERE email = ?",
            (email.strip().lower(),),
        ).fetchone()
        is not None
    )


def _is_sub_deleted(conn: sqlite3.Connection, sub: str) -> bool:
    """Keycloak sub có trong tombstone `deleted_accounts` không."""
    return (
        conn.execute(
            "SELECT 1 FROM deleted_accounts WHERE keycloak_sub = ?", (sub,)
        ).fetchone()
        is not None
    )


def resolve_identity(
    request: Request,
    conn: sqlite3.Connection,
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
    if check_revoked and jti and kc_cache.is_revoked(jti):
        deny("token_revoked", jti=jti)
        raise InvalidTokenError("Token đã thu hồi (đăng xuất hoặc xoá tài khoản).")
    token_type = payload.get("type")
    if token_type == "lead":
        lead_id = payload.get("lead_id")
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None:
            raise InvalidTokenError("Lead trong token không tồn tại.")
        if check_tombstone and _is_email_deleted(conn, lead["email"] or ""):
            deny("lead_email_deleted", lead_id=lead_id)
            raise InvalidTokenError("Email của lead này đã xoá tài khoản.")
        regions: list[str] = []
        try:
            raw_regions = json.loads(lead["regions"] or "[]")
        except (ValueError, TypeError):
            raw_regions = []
        for raw in raw_regions or []:
            code = labels.resolve_province(conn, str(raw))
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
        if check_tombstone and _is_sub_deleted(conn, sub):
            deny("account_deleted", keycloak_sub=sub)
            raise InvalidTokenError("Tài khoản đã xoá.")
        if kc_cache.profile_enabled(sub) is False:
            deny("account_disabled", keycloak_sub=sub)
            raise InvalidTokenError("Tài khoản đã bị vô hiệu hoá trên Keycloak.")
        return Identity(tier="account", keycloak_sub=sub, email=email, jti=jti, exp=exp)
    raise InvalidTokenError("Token không rõ loại (thiếu type/sub).")


def check_metric(identity: Identity, metric: str) -> None:
    """403 khi tầng không được xem chỉ số này (vd Khách xin views)."""
    need = policy.metric_min_tier(metric)
    if policy.tier_rank(identity.tier) < policy.tier_rank(need):
        deny("metric_forbidden", metric=metric, tier=identity.tier)
        raise ForbiddenError(f"Tầng {identity.tier} không được xem chỉ số '{metric}'.")


def check_breakdown(identity: Identity, by: str) -> None:
    """403 khi tầng không được breakdown theo chiều này."""
    need = policy.breakdown_min_tier(by)
    allowed = False
    if need == "lead_industry":
        allowed = identity.is_lead_industry or identity.tier == "account"
    elif need == "lead":
        allowed = policy.tier_rank(identity.tier) >= policy.tier_rank("lead")
    else:  # guest
        allowed = True
    if not allowed:
        deny("breakdown_forbidden", by=by, tier=identity.tier)
        raise ForbiddenError(f"Tầng {identity.tier} không được breakdown theo '{by}'.")


def check_hex_res(identity: Identity, res: int) -> None:
    """403 khi tầng không được xem H3 ở res này (vd Khách xin res 7)."""
    need = policy.HEX_MIN_TIER.get(res)
    if need is None:
        raise ForbiddenError(f"Không hỗ trợ res={res} (chỉ 7/8).")
    if need == "lead":
        allowed = policy.tier_rank(identity.tier) >= policy.tier_rank("lead")
    elif need == "lead_region":
        allowed = identity.is_lead_region or identity.tier == "account"
    else:
        allowed = True
    if not allowed:
        deny("hex_res_forbidden", res=res, tier=identity.tier)
        raise ForbiddenError(f"Tầng {identity.tier} không được xem H3 res {res}.")


def check_hex_res_scope(
    identity: Identity, res: int, region: str | None, province: str | None,
) -> None:
    """403 khi account xin H3 res 8 mà không khoanh vùng (policy.py:
    hex_res8_requires_scope — luật quyền nằm ở policy, không ở router)."""
    if (
        res == 8
        and policy.hex_res8_requires_scope(identity.tier)
        and not region
        and not province
    ):
        deny("hex_res8_no_scope", tier=identity.tier, res=res)
        raise ForbiddenError(
            "H3 res 8 cần tham số region hoặc province để khoanh vùng."
        )


class ForbiddenError(Exception):
    """Lỗi 403 nội bộ — router đổi thành {"error": {...}}."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message
