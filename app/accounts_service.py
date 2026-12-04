"""Chuyển đổi lead → tài khoản (dùng chung) + pipeline tạo tài khoản tự động.

BE 40c: Keycloak làm hết identity, BE không lưu user nữa.

Hai đường vào cùng gọi `convert_lead` (BE 40):
- `POST /v1/accounts` (thủ công): lead đã verify tự đăng ký bằng lead token.
- Pipeline sau OTP verify (BE 40b): tự động chạy khi lead xác thực xong.

Một người = một danh tính, email là khoá nghiệp vụ (kiến trúc Lead↔User
P1): create-or-link theo email — tài khoản nằm ở Keycloak (Admin API),
link lead bằng `leads.converted_keycloak_sub` (UUID) + email; seed
grants, copy consents, queue CRM `account_created` dạng UPDATE trong CÙNG
1 transaction DB. Đồng bộ = 1 transaction + CRM qua `crm_outbox` (INSERT
trực tiếp qua repo — `crm.queue_outbox` service tự commit nên không dùng
trong transaction này).

Mật khẩu ngẫu nhiên pipeline: 12 ký tự chữ+số (module `secrets`) — chỉ
còn hàm sinh ở đây; hash nằm ở Keycloak, BE không hash nữa (BE 40c xoá
app/passwords.py + argon2-cffi khỏi requirements).
"""

import datetime
import hashlib
import json
import logging
import secrets
import string

from sqlalchemy.ext.asyncio import AsyncSession

from . import access_log, keycloak_admin
from . import email as email_mod
from .core import config
from .core.constants import ACTIVATION_TOKEN_BYTES, RANDOM_PASSWORD_LENGTH
from .core.exceptions import ActivationTokenError, ConversionError
from .repositories import (
    activation_tokens as activation_tokens_repo,
)
from .repositories import (
    consents as consents_repo,
)
from .repositories import (
    crm as crm_repo,
)
from .repositories import (
    deleted_accounts as deleted_accounts_repo,
)
from .repositories import (
    grants as grants_repo,
)
from .repositories import (
    leads as leads_repo,
)
from .utils.time import as_aware, now

logger = logging.getLogger("awing.backend.accounts_service")

_ALPHABET = string.ascii_letters + string.digits

# Re-export để router cũ (`from ..accounts_service import ...`) vẫn chạy;
# định nghĩa gốc đã dời sang core.exceptions (wave 1A).
__all__ = [
    "ActivationTokenError",
    "ConversionError",
    "consume_activation_token",
    "convert_lead",
    "create_activation_token",
    "generate_random_password",
    "is_email_deleted",
    "is_sub_deleted",
    "lookup_activation_token",
    "resend_activation",
    "reset_password",
    "run_account_pipeline",
    "seed_grants",
]


def generate_random_password(length: int = RANDOM_PASSWORD_LENGTH) -> str:
    """Mật khẩu ngẫu nhiên `length` ký tự chữ+số (module `secrets`)."""
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


async def is_email_deleted(session: AsyncSession, email: str) -> bool:
    """Email đã xoá tài khoản (bảng deleted_accounts) thì không tạo lại —
    xoá là cuối cùng (NĐ 13)."""
    return await deleted_accounts_repo.is_email_deleted(session, email)


async def is_sub_deleted(session: AsyncSession, keycloak_sub: str) -> bool:
    """Keycloak sub có trong tombstone `deleted_accounts` không — dùng
    khi lead row đã bị ẩn danh hoá sau DELETE (email gốc không còn)."""
    return await deleted_accounts_repo.is_sub_deleted(session, keycloak_sub)


def _profile_attributes(lead) -> dict:
    """Hồ sơ lead → Keycloak user attributes (regions = đa trị)."""
    attrs: dict = {}
    if lead["phone"]:
        attrs["phone"] = [lead["phone"]]
    if lead["company"]:
        attrs["company"] = [lead["company"]]
    if lead["industry"]:
        attrs["industry"] = [lead["industry"]]
    if lead["brand"]:
        attrs["brand"] = [lead["brand"]]
    try:
        regions = json.loads(lead["regions"] or "[]")
    except (ValueError, TypeError):
        regions = []
    if regions:
        attrs["regions"] = [str(r) for r in regions]
    return attrs


async def seed_grants(session: AsyncSession, email: str, lead) -> None:
    """Seed quyền mở khoá từ lead.industry/regions lúc chuyển đổi.

    BẢN ĐỀ XUẤT, CHỜ DUYỆT (luật "quyền chỉ tích luỹ" — kiến trúc §4):
    grants chỉ thêm, không xoá. Sửa profile thêm ngành/khu vực mới thì
    seed thêm; không thu hồi grant cũ. Nếu tran chốt thu hồi, đổi luật ở
    đây + PATCH /v1/me (không đổi Data API). BE 40c: grants key bằng
    email, không còn cột user_id.
    """
    email_norm = email.strip().lower()
    if lead["industry"]:
        await grants_repo.seed_grant(
            session, email_norm, "industry", lead["industry"], "registration", lead["id"]
        )
    try:
        regions = json.loads(lead["regions"] or "[]")
    except (ValueError, TypeError):
        regions = []
    for region in regions or []:
        await grants_repo.seed_grant(
            session, email_norm, "region", str(region), "registration", lead["id"]
        )


async def _copy_lead_consents(session: AsyncSession, lead_id: int, email: str) -> None:
    """Chuyển trạng thái đồng ý mới nhất của lead sang bảng consents hợp
    nhất (key email) — từ R2, mọi ghi consent mới vào bảng này."""
    email_norm = email.strip().lower()
    rows = await consents_repo.latest_by_lead(session, lead_id)
    seen: set[str] = set()
    for row in rows:
        if row["purpose"] in seen:
            continue
        seen.add(row["purpose"])
        await consents_repo.insert(session, email_norm, row["purpose"], bool(row["granted"]), "lead_form")


async def convert_lead(
    session: AsyncSession,
    lead,
    *,
    password: str | None = None,
    email_verified: bool = True,
) -> tuple[dict, bool]:
    """Chuyển đổi lead đã xác thực thành tài khoản Keycloak.

    - Chưa có user Keycloak với email lead → TẠO MỚI qua Admin API
      (mật khẩu truyền vào — None = không đặt mật khẩu lúc tạo; tài khoản
      OIDC-only vẫn đăng nhập được bằng Keycloak).
    - Đã có user → LINK (không tạo trùng, không đổi attributes của họ).
      Nếu caller truyền `password` (đăng ký thủ công kèm mật khẩu) thì
      đặt lại mật khẩu Keycloak của họ (lead token đã chứng minh sở hữu
      email qua OTP).
    - `email_verified`: False khi pipeline tạo (chờ click link kích hoạt
      mới thành True); True khi chuyển đổi thủ công qua /v1/accounts
      (lead token đã chứng minh sở hữu email qua OTP).
    - Lead đã chuyển đổi rồi → trả user Keycloak đã link, không làm lại.
    Trả (kc_user_dict, created). Lỗi nghiệp vụ → ConversionError;
    Keycloak lỗi → KeycloakUnavailable (caller đổi thành 503).
    """
    lead_email = (lead["email"] or "").strip().lower()
    if await is_email_deleted(session, lead_email):
        raise ConversionError(
            403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ."
        )
    if lead["converted_keycloak_sub"]:
        existing = await keycloak_admin.get_user(lead["converted_keycloak_sub"])
        if existing is not None:
            return existing, False
    kc_user = await keycloak_admin.get_user_by_email(lead_email)
    created = kc_user is None
    if created:
        kc_user = await keycloak_admin.create_user(
            email=lead_email,
            name=lead["name"],
            password=password,
            email_verified=email_verified,
            attributes=_profile_attributes(lead),
        )
    else:
        if not kc_user.get("enabled", True):
            raise ConversionError(
                403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ."
            )
        if password is not None:
            await keycloak_admin.set_password(kc_user["id"], password)
    keycloak_sub = kc_user["id"]
    try:
        await leads_repo.mark_converted(session, lead["id"], keycloak_sub)
        await seed_grants(session, lead_email, lead)
        await _copy_lead_consents(session, lead["id"], lead_email)
        # Queue CRM TRONG CÙNG transaction (INSERT trực tiếp qua repo,
        # không dùng crm.queue_outbox service — hàm đó commit ngay, sẽ
        # phá vỡ tính nguyên tử của chuyển đổi: lỗi ở bước sau không
        # rollback được bước trước).
        # ref_id = lead_id (INTEGER); keycloak_sub nằm trong payload JSON.
        await crm_repo.queue_outbox(
            session,
            "account_created",
            lead["id"],
            json.dumps(
                {
                    "account_id": keycloak_sub,
                    "keycloak_sub": keycloak_sub,
                    "lead_id": lead["id"],
                    "email": lead_email,
                    "name": lead["name"],
                    "company": lead["company"],
                    "type": "UPDATE",  # lead đã có trong CRM từ lúc verify
                },
                ensure_ascii=False,
            ),
        )
        await session.commit()
    except Exception:
        await session.rollback()
        logger.exception("Chuyển đổi lead #%s thất bại", lead["id"])
        raise
    return kc_user, created


def _activation_url(raw_token: str) -> str:
    frontend = (
        config.FRONTEND_ORIGINS[0] if config.FRONTEND_ORIGINS else "http://localhost:3000"
    )
    return f"{frontend}/account/activate?token={raw_token}"


async def create_activation_token(
    session: AsyncSession, email: str, keycloak_sub: str | None
) -> str:
    """Tạo token kích hoạt: trả token GỐC (chỉ caller này được thấy — gửi
    vào email rồi quên); DB chỉ lưu SHA-256 hash, hết hạn sau
    ACTIVATION_LINK_TTL_DAYS ngày, dùng 1 lần (cột used_at). BE 40c:
    token gắn với email + Keycloak sub (không còn user_id)."""
    raw = secrets.token_urlsafe(ACTIVATION_TOKEN_BYTES)
    token_hash = hashlib.sha256(raw.encode()).hexdigest()
    expires = now() + datetime.timedelta(days=config.ACTIVATION_LINK_TTL_DAYS)
    await activation_tokens_repo.create(
        session,
        (email or "").strip().lower(),
        keycloak_sub,
        token_hash,
        expires,
    )
    await session.commit()
    return raw


async def lookup_activation_token(
    session: AsyncSession, raw_token: str
) -> tuple[dict, str, str | None]:
    """Tra token kích hoạt: trả (token_row, email, keycloak_sub). Token lạ
    → 404; đã dùng → 410 USED; hết hạn → 410 EXPIRED. Token gắn với đúng
    1 tài khoản nên không kích hoạt hộ tài khoản khác được."""
    token_hash = hashlib.sha256((raw_token or "").encode()).hexdigest()
    row = await activation_tokens_repo.get_by_token_hash(session, token_hash)
    if row is None:
        raise ActivationTokenError(
            404, "ACTIVATION_TOKEN_NOT_FOUND", "Liên kết kích hoạt không đúng."
        )
    if row["used_at"] is not None:
        raise ActivationTokenError(
            410, "ACTIVATION_LINK_USED", "Liên kết này đã được dùng rồi."
        )
    if now() > as_aware(row["expires_at"]):
        raise ActivationTokenError(
            410, "ACTIVATION_LINK_EXPIRED", "Liên kết kích hoạt đã hết hạn."
        )
    return row, row["email"], row["keycloak_sub"]


async def consume_activation_token(session: AsyncSession, token_row) -> None:
    """Đánh dấu token đã dùng (1 transaction). Mật khẩu + emailVerified
    đã được đặt qua Keycloak Admin API TRƯỚC khi gọi hàm này (xem
    app/routers/activation.py) — hàm này chỉ ghi DB."""
    await activation_tokens_repo.mark_used(session, token_row["id"], now())
    await session.commit()


async def run_account_pipeline(session: AsyncSession, lead_id: int) -> dict | None:
    """Pipeline tạo tài khoản tự động sau OTP verify (BE 40b, BE 40c
    chuyển sang Keycloak).

    - Chưa có user Keycloak với email lead → tạo user Keycloak (mật khẩu
      ngẫu nhiên 12 ký tự, `temporary: false`, không required action),
      tạo token kích hoạt, gửi email gồm mật khẩu tạm thời + link kích
      hoạt. Tài khoản active ngay, emailVerified=false (click link mới
      thành true) — mật khẩu ngẫu nhiên đăng nhập được ngay cả khi chưa
      click link.
    - Đã có user → chỉ LINK (convert_lead), KHÔNG gửi email mật khẩu,
      KHÔNG đổi mật khẩu của họ.
    - Lead đã chuyển đổi rồi → không làm gì (None).
    Trả dict kết quả; mọi lỗi đều log + trả None (caller bọc try/except
    thêm một lớp — pipeline lỗi không được làm verify fail).
    """
    try:
        lead = await leads_repo.get_by_id(session, lead_id)
        if lead is None or not lead["verified"]:
            return None
        if lead["converted_keycloak_sub"] is not None:
            return None
        lead_email = (lead["email"] or "").strip().lower()
        existing = await keycloak_admin.get_user_by_email(lead_email)
        if existing is None:
            password = generate_random_password()
            kc_user, _created = await convert_lead(
                session, lead, password=password, email_verified=False
            )
            raw_token = await create_activation_token(
                session, lead_email, kc_user["id"]
            )
            url = _activation_url(raw_token)
            email_sent = email_mod.send_account_activation(
                lead_email, password, url, lead["language"] or "vi"
            )
            if not email_sent:
                # Tài khoản + token đã lưu — user chưa nhận được mật khẩu.
                # Gửi lại bằng POST /v1/auth/resend-activation (M4).
                logger.error(
                    "Pipeline lead #%s: tạo tài khoản Keycloak %s xong nhưng gửi email "
                    "kích hoạt thất bại (EMAIL_PROVIDER=%s)",
                    lead_id, lead_email, config.EMAIL_PROVIDER,
                )
            await access_log.log_identity_audit(
                lead_email,
                "account_created",
                {"lead_id": lead["id"], "keycloak_sub": kc_user["id"], "pipeline": True},
            )
            return {
                "keycloak_sub": kc_user["id"],
                "created": True,
                "email_sent": email_sent,
            }
        kc_user, _created = await convert_lead(session, lead)
        await access_log.log_identity_audit(
            lead_email,
            "account_linked",
            {"lead_id": lead["id"], "keycloak_sub": kc_user["id"], "pipeline": True},
        )
        return {"keycloak_sub": kc_user["id"], "created": False, "linked": True}
    except Exception:
        logger.exception("Pipeline tạo tài khoản cho lead #%s thất bại", lead_id)
        return None


async def resend_activation(session: AsyncSession, email: str, keycloak_sub: str) -> bool:
    """Gửi lại email kích hoạt (M4, POST /v1/auth/resend-activation).

    Mật khẩu ngẫu nhiên mới (12 ký tự) → đặt qua Admin API → token
    kích hoạt mới → email (mật khẩu + link). Dùng chung helper sinh
    mật khẩu + gửi email với pipeline (không duplicate code). Caller đã
    kiểm tra user Keycloak tồn tại VÀ emailVerified=false; lỗi Keycloak
    (503/400) để router map thành response.
    """
    password = generate_random_password()
    await keycloak_admin.set_password(keycloak_sub, password)
    raw_token = await create_activation_token(session, email, keycloak_sub)
    url = _activation_url(raw_token)
    return email_mod.send_account_activation(email, password, url, "vi")


async def reset_password(session: AsyncSession, email: str, keycloak_sub: str) -> bool:
    """Quên mật khẩu (M4, POST /v1/auth/forgot-password).

    Mật khẩu ngẫu nhiên mới (12 ký tự) → đặt qua Admin API → email chứa
    mật khẩu mới (user đăng nhập ngay được; đổi lại sau qua link kích
    hoạt). Caller đã kiểm tra user Keycloak tồn tại.
    """
    password = generate_random_password()
    await keycloak_admin.set_password(keycloak_sub, password)
    return email_mod.send_new_password(email, password, "vi")
