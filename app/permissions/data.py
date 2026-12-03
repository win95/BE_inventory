"""Kiểm tra quyền tầng cho Data API (wave 1A).

Dời từ ``data_api/tiers.py`` (``check_metric`` / ``check_breakdown`` /
``check_hex_res`` / ``check_hex_res_scope``) — giữ nguyên logic, kể cả
``hex_res8_requires_scope``; ma trận giá trị nằm ở ``permissions/policy.py``.
"""

from __future__ import annotations

from ..core.exceptions import ForbiddenError
from ..dependencies.auth import Identity, deny
from . import policy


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
