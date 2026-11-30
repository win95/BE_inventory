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

from .. import config
from . import labels, policy

logger = logging.getLogger("awing.data_api.tiers")


@dataclass
class Identity:
    """Danh tính đã xác thực cho một request /v1/*."""

    tier: str = "guest"  # 'guest' | 'lead' | 'account'
    lead_id: int | None = None
    user_id: int | None = None
    email: str | None = None
    industry: str | None = None  # lead.industry (Lead+Ngành khi có)
    regions: list[str] = field(default_factory=list)  # province code đã resolve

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


def resolve_identity(request: Request, conn: sqlite3.Connection) -> Identity:
    """Token -> Identity. Không header = guest. Token sai = 401."""
    payload = _decode_token(request)
    if payload is None:
        return Identity(tier="guest")
    token_type = payload.get("type")
    if token_type == "lead":
        lead_id = payload.get("lead_id")
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None:
            raise InvalidTokenError("Lead trong token không tồn tại.")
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
        )
    if token_type == "user" or "sub" in payload:
        # JWT user mới (BE 39-40) có type="user" + sub là id số của users.
        # JWT Google R1 KHÔNG có claim "type" — token có "sub" (google_sub)
        # được coi là account (tương thích ngược).
        email = (payload.get("email") or "").strip().lower()
        user = None
        if token_type == "user" and payload.get("sub") is not None:
            try:
                user = conn.execute(
                    "SELECT * FROM users WHERE id = ?", (int(payload["sub"]),)
                ).fetchone()
            except (ValueError, TypeError):
                user = None
        if user is None and payload.get("sub"):
            user = conn.execute(
                "SELECT * FROM users WHERE google_sub = ?", (str(payload["sub"]),)
            ).fetchone()
        if user is None and email:
            user = conn.execute(
                "SELECT * FROM users WHERE email = ?", (email,)
            ).fetchone()
        if user is None:
            raise InvalidTokenError("Token không gắn với người dùng nào.")
        if "status" in user.keys() and user["status"] == "deleted":
            # Tài khoản đã xoá (DELETE /v1/me) thì token hết hiệu lực ngay.
            raise InvalidTokenError("Tài khoản đã xoá.")
        return Identity(tier="account", user_id=user["id"], email=email)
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


class ForbiddenError(Exception):
    """Lỗi 403 nội bộ — router đổi thành {"error": {...}}."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message
