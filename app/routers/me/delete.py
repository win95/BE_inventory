"""Xoá tài khoản — DELETE /v1/me (tách từ routers/me.py, wave 3B).

THỨ TỰ ĐÃ CHỌN (BE 40c fix M3 — BE trước, Keycloak sau), giữ nguyên
tuyệt đối:
1. Ghi tombstone + ẩn danh hoá BE trong 1 transaction TRƯỚC. Nếu
   xoá Keycloak sau đó fail → 503, nhưng dữ liệu BE đã ẩn danh và
   tombstone đã có; user đăng nhập lại được (user Keycloak còn) và
   retry DELETE được — không còn trạng thái dở dang "Keycloak mất,
   PII còn nguyên, không tombstone, không retry được" như thứ tự cũ.
2. Xoá user Keycloak qua Admin API. Đã xoá rồi (404) thì coi như xong.
- Tombstone INSERT OR IGNORE + mọi UPDATE/DELETE theo email/sub đều
  idempotent nên DELETE retry bao nhiêu lần cũng an toàn; CRM chỉ
  nhận 1 lần DELETE (kiểm tra tombstone đã có trước transaction).
- BE: ghi tombstone vào `deleted_accounts` (token cũ hết hiệu lực
  ngay + chặn tạo lại tài khoản bằng email này); TẤT CẢ lead row
  theo email đều ẩn danh hoá (không chỉ row đã convert — giữ
  converted_keycloak_sub); activation token rows XOÁ hẳn theo
  email/sub; grants/views/history/docs: XOÁ hẳn; consents GIỮ LẠI
  dạng ẩn danh (nghĩa vụ lưu nhật ký đồng ý); newsletter/event/job/
  contact: ẩn danh email/tên/SĐT; export_jobs của người này: xoá
  row + file (sau commit, best-effort).
- CRM nhận DELETE qua crm_outbox.
- Cả `export_jobs` và `data_access_log` đều ở lại DATABASE_URL
  (ACM read-only) nên cascade vẫn 1 transaction như cũ.
"""

import hashlib
import json
import logging
import time
from pathlib import Path as _Path

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ... import access_log, db, kc_cache, keycloak_admin
from ...core import config
from ...core.errors import error_response as _error
from ...dependencies.auth import require_account
from ...keycloak_admin import KeycloakUnavailable
from ...repositories import access_log as access_log_repo
from ...repositories import activation_tokens as activation_tokens_repo
from ...repositories import consents as consents_repo
from ...repositories import contacts as contacts_repo
from ...repositories import crm as crm_repo
from ...repositories import deleted_accounts as deleted_accounts_repo
from ...repositories import documents as documents_repo
from ...repositories import events as events_repo
from ...repositories import export_jobs as export_jobs_repo
from ...repositories import grants as grants_repo
from ...repositories import jobs as jobs_repo
from ...repositories import leads as leads_repo
from ...repositories import newsletter as newsletter_repo
from ...repositories import views as views_repo
from ._common import _lead_for_identity

logger = logging.getLogger("awing.backend.me")

router = APIRouter()


@router.delete("/v1/me")
async def delete_me(request: Request, session: AsyncSession = Depends(db.get_app_session)):
    """Xoá tài khoản (NĐ 13): ẩn danh hoá dữ liệu BE + xoá user Keycloak."""
    identity, err = await require_account(request, session, allow_tombstone=True)
    if err is not None:
        return err
    keycloak_sub = identity.keycloak_sub
    email_norm = (identity.email or "").strip().lower()
    lead = await _lead_for_identity(session, identity)
    lead_id = lead["id"] if lead else None
    already_deleted = await deleted_accounts_repo.is_sub_deleted(session, keycloak_sub)
    anon = (
        "deleted-"
        + hashlib.sha256(f"{keycloak_sub}:{email_norm}:{config.JWT_SECRET}".encode()).hexdigest()[:16]
        + "@anonymized.local"
    )
    # Thu thập file cá nhân để xoá sau commit (CV + file export).
    cv_files = await jobs_repo.file_paths_by_email(session, email_norm)
    export_files = await export_jobs_repo.file_paths_by_owner(session, email_norm)
    try:
        await deleted_accounts_repo.insert_tombstone(session, keycloak_sub, email_norm)
        # Lead: name/phone/company là NOT NULL (schema R1) nên ẩn danh
        # bằng placeholder, không NULL được. Ẩn danh TẤT CẢ row theo
        # email (kể cả lead chưa convert) + row đã convert theo sub
        # (phòng khi email row lệch case so với token).
        # message = '' (không NULL): DB tạo từ schema cũ có leads.message
        # NOT NULL (xem db.py migrate) — NULL làm DELETE 500 IntegrityError.
        await leads_repo.anonymize_for_delete(session, anon, email_norm, keycloak_sub)
        # Token kích hoạt còn lại (chưa dùng/hết hạn) phải xoá — không để
        # link kích hoạt cũ sống sau khi tài khoản đã xoá.
        await activation_tokens_repo.delete_by_email_or_sub(session, email_norm, keycloak_sub)
        await grants_repo.delete_by_email(session, email_norm)
        await views_repo.delete_by_email(session, email_norm)
        await access_log_repo.delete_by_email(session, email_norm)
        await documents_repo.delete_by_email(session, email_norm)
        await consents_repo.anonymize_email(session, anon, email_norm)
        await newsletter_repo.anonymize_email(session, anon, email_norm)
        # Mỗi bảng có NOT NULL khác nhau nên viết riêng, không dùng vòng lặp:
        # event/job: name NOT NULL, phone nullable; contact: name/phone/
        # message đều NOT NULL (message là nội dung cá nhân → xoá trắng).
        await events_repo.anonymize_email(session, anon, email_norm)
        await jobs_repo.anonymize_email(session, anon, email_norm)
        await contacts_repo.anonymize_email(session, anon, email_norm)
        await export_jobs_repo.delete_by_owner(session, email_norm)
        # CRM chỉ nhận 1 lần DELETE: retry (tombstone đã có từ lần trước)
        # thì bỏ qua, tránh gửi trùng.
        if not already_deleted:
            await crm_repo.queue_outbox(
                session,
                "account_deleted",
                lead_id or 0,
                json.dumps(
                    {
                        "account_id": keycloak_sub,
                        "keycloak_sub": keycloak_sub,
                        "email_hash": anon,
                        "type": "DELETE",
                    },
                    ensure_ascii=False,
                ),
            )
        # Commit ở đây là có chủ đích (ngoại lệ D-3): tombstone + ẩn danh
        # toàn bộ bảng là 1 transaction, phải persist trước khi xóa user
        # Keycloak + dọn file sau commit; không service nào sở hữu
        # handler này.
        await session.commit()
    except Exception:
        await session.rollback()
        logger.exception("DELETE /v1/me %s thất bại", keycloak_sub)
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    await access_log.log_identity_audit(
        email_norm, "account_deleted", {"keycloak_sub": keycloak_sub}
    )
    # Xoá file cá nhân sau commit (best-effort — lỗi thì ghi log, không
    # làm hỏng response; file mồ côi không chứa email thật sau khi DB
    # đã ẩn danh, nhưng xoá vẫn đúng hơn).
    for rel in cv_files:
        try:
            p = (_Path(config.UPLOADS_DIR) / rel).resolve()
            base = _Path(config.UPLOADS_DIR).resolve()
            if base in p.parents and p.exists():
                p.unlink()
        except Exception:
            logger.warning("Không xoá được CV %s", rel, exc_info=True)
    for rel in export_files:
        try:
            p = (_Path(config.EXPORTS_DIR) / rel).resolve()
            base = _Path(config.EXPORTS_DIR).resolve()
            if base in p.parents and p.exists():
                p.unlink()
        except Exception:
            logger.warning("Không xoá được file export %s", rel, exc_info=True)
    # Keycloak xoá SAU transaction BE (M3): fail → 503 nhưng BE đã ẩn
    # danh + tombstone đã có, user đăng nhập lại (user Keycloak còn)
    # rồi retry DELETE — lần 2 vào được nhờ allow_tombstone=True.
    try:
        await keycloak_admin.delete_user(keycloak_sub)
    except KeycloakUnavailable:
        return _error(
            503,
            "KEYCLOAK_UNAVAILABLE",
            "Dữ liệu trên BE đã ẩn danh, nhưng chưa xoá được user Keycloak — "
            "đăng nhập lại rồi thử xoá lần nữa.",
        )
    # Thu hồi token đang gọi (Redis `redis-be`): token hết hiệu lực ngay
    # cả khi tombstone chưa kịp chặn ở đâu đó (denylist check trong
    # dependencies/auth.py: resolve_identity). Token cũ không có jti thì bỏ qua.
    if identity.jti and identity.exp:
        await kc_cache.revoke_jti(identity.jti, max(0, int(identity.exp - time.time())))
    return {"deleted": True}
