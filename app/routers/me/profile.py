"""Hồ sơ tài khoản — GET / PATCH /v1/me (tách từ routers/me.py, wave 3B).

Thứ tự xử lý giữ nguyên: require_account (401/403 + rate limit GET
5/phút) -> PATCH: rate limit riêng 5/phút -> Keycloak update TRƯỚC
(503 khi KC lỗi, không ghi DB nửa vời) -> mirror lead + consents +
grants tích lũy + CRM trong 1 transaction PG.
"""

import json
import logging

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ... import db, keycloak_admin
from ...core import config
from ...core.errors import error_response as _error
from ...dependencies.auth import require_account
from ...dependencies.rate_limit import check_rate_limit
from ...keycloak_admin import KeycloakUnavailable
from ...repositories import consents as consents_repo
from ...repositories import crm as crm_repo
from ...repositories import grants as grants_repo
from ...repositories import leads as leads_repo
from ...schemas import MePatchPayload
from ._common import (
    _account_type_from_request,
    _lead_for_identity,
    _profile,
)

logger = logging.getLogger("awing.backend.me")

router = APIRouter()


@router.get("/v1/me")
async def get_me(request: Request, session: AsyncSession = Depends(db.get_app_session)):
    identity, err = await require_account(request, session)
    if err is not None:
        return err
    profile = await _profile(session, identity, _account_type_from_request(request))
    if profile["status"] == "deleted":
        # User bị disable trên Keycloak (không qua DELETE /v1/me) — token
        # hết hiệu lực ngay khi KC đọc được.
        return _error(401, "INVALID_TOKEN", "Tài khoản đã xoá.")
    return profile


@router.patch("/v1/me")
async def patch_me(
    payload: MePatchPayload,
    request: Request,
    session: AsyncSession = Depends(db.get_app_session),
):
    identity, err = await require_account(request, session)
    if err is not None:
        return err
    if resp := await check_rate_limit(
        f"me-patch:user:{identity.keycloak_sub}",
        config.ME_PATCH_RATE_LIMIT_PER_MINUTE,
        message="Sửa hồ sơ quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    email_norm = (identity.email or "").strip().lower()
    updates: dict[str, object] = {}
    if payload.name is not None:
        updates["name"] = payload.name
    if payload.phone is not None:
        updates["phone"] = payload.phone
    if payload.company is not None:
        updates["company"] = payload.company
    if payload.industry is not None:
        updates["industry"] = payload.industry
    if payload.brand is not None:
        updates["brand"] = payload.brand
    if payload.regions is not None:
        updates["regions"] = json.dumps(payload.regions, ensure_ascii=False)
    if payload.notes is not None:
        updates["notes"] = payload.notes
    lead = await _lead_for_identity(session, identity)
    lead_id = lead["id"] if lead else None
    # 1. Keycloak attributes là nguồn thật — cập nhật TRƯỚC (lỗi thì 503,
    #    không ghi DB nửa vời).
    if updates:
        kc_attrs: dict = {}
        for key in ("phone", "company", "industry", "brand", "notes"):
            if key in updates:
                kc_attrs[key] = [updates[key]]
        if "regions" in updates:
            kc_attrs["regions"] = list(payload.regions or [])
        try:
            await keycloak_admin.update_user_attributes(
                identity.keycloak_sub,
                kc_attrs,
                name=payload.name,
            )
        except KeycloakUnavailable:
            return _error(
                503,
                "KEYCLOAK_UNAVAILABLE",
                "Dịch vụ hồ sơ chưa sẵn sàng, thử lại sau.",
            )
    # 2. Mirror sang lead đã link + consents + grants + CRM (1 transaction).
    try:
        if lead_id:
            # Mirror sang lead đã link: cùng các cột hồ sơ (trừ name —
            # leads.name là tên lead, PATCH /v1/me đổi tên tài khoản
            # không ghi đè tên lead gốc; các cột còn lại mirror như cũ).
            mirror = {k: v for k, v in updates.items() if k != "name"}
            if mirror:
                await leads_repo.patch(session, lead_id, mirror)
            if payload.consentMarketing is not None:
                await leads_repo.set_consent_marketing(
                    session, lead_id, bool(payload.consentMarketing)
                )
        if payload.consentMarketing is not None:
            # Consent là của NGƯỜI (key email), không tách lead/user.
            await consents_repo.insert(
                session,
                email_norm,
                "marketing",
                bool(payload.consentMarketing),
                source="profile_patch",
            )
        # Quyền CHỈ TÍCH LUỸ (bản đề xuất chờ duyệt — xem accounts_service.seed_grants):
        # thêm ngành/khu vực mới thì seed grant mới, không thu hồi grant cũ.
        if payload.industry is not None:
            await grants_repo.seed_grant(
                session, email_norm, "industry", payload.industry,
                "profile_patch", lead_id,
            )
        if payload.regions is not None:
            for region in payload.regions:
                await grants_repo.seed_grant(
                    session, email_norm, "region", str(region),
                    "profile_patch", lead_id,
                )
        if lead_id:
            # Queue CRM TRONG CÙNG transaction (INSERT trực tiếp — xem
            # accounts.py: crm.queue_outbox commit ngay, phá tính nguyên tử).
            await crm_repo.queue_outbox(
                session,
                "lead_profile_updated",
                lead_id,
                json.dumps(
                    {
                        "account_id": identity.keycloak_sub,
                        "keycloak_sub": identity.keycloak_sub,
                        "lead_id": lead_id,
                        "email": email_norm,
                        "updates": dict(updates),
                        "type": "UPDATE",
                    },
                    ensure_ascii=False,
                ),
            )
        # Commit ở đây là có chủ đích (ngoại lệ D-3): kết thúc transaction
        # mirror lead + consents + grants + CRM outbox (bước 2); không
        # service nào sở hữu handler này.
        await session.commit()
    except Exception:
        await session.rollback()
        logger.exception("PATCH /v1/me %s thất bại", identity.keycloak_sub)
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    return await _profile(session, identity, _account_type_from_request(request))
