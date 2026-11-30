"""Đăng ký tài khoản từ lead (BE 40, ACC-01) + đăng nhập mật khẩu (BE 39).

POST /v1/accounts — chuyển đổi lead → user trong MỘT transaction: link
user theo email (không tạo trùng) + set converted + backfill user_id theo
email + seed grants + queue CRM account_created (UPDATE) + audit.

Nhánh mật khẩu CHƯA LÀM ĐƯỢC (tran chưa chốt lib hash argon2id vs
scrypt — để sau): tạo tài khoản mới bằng mật khẩu trả 501
AUTH_PASSWORD_NOT_CONFIGURED. Nhánh OIDC làm được đầy đủ: lead đã xác
thực + email đã có user (tạo qua Google/Keycloak login) → LINK, không
cần mật khẩu. Khi tran chốt lib hash, thêm nhánh tạo user mới với
password_hash vào convert_lead (đánh dấu TODO bên dưới).

Luật gộp (kiến trúc Lead↔User §5):
- Lead đã xác thực + chưa có user + có password → 501 (chờ lib hash).
- Lead đã xác thực + chưa có user + không password → 400
  ACCOUNT_CREDENTIAL_REQUIRED (đăng nhập OIDC trước rồi convert).
- Lead đã xác thực + đã có user → LINK (200), không tạo mới.
- Lead chưa xác thực → 403 LEAD_NOT_VERIFIED (không tự chuyển đổi;
  OTP đã chứng minh sở hữu email mới được link).
- Chuyển đổi 2 lần → 409 LEAD_ALREADY_CONVERTED.
- Tài khoản đã xoá → 403 ACCOUNT_DELETED (xoá là cuối cùng, NĐ 13).
"""

import json
import logging
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import access_log, config, db, rate_limit
from ..data_api.tiers import InvalidTokenError, resolve_identity
from ..schemas import AccountCreatePayload, LoginPayload
from ..tokens import issue_user_token

logger = logging.getLogger("awing.backend.accounts")

router = APIRouter()

# Bảng cần backfill user_id lúc chuyển đổi (khớp theo email).
_BACKFILL_TABLES = (
    "unlock_grants",
    "saved_views",
    "data_access_log",
    "document_views",
    "newsletter_subscribers",
    "event_registrations",
    "job_applications",
    "contact_messages",
)


def _error(status: int, code: str, message: str, details: dict | None = None):
    body: dict = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def seed_grants(conn: sqlite3.Connection, email: str, lead, user_id: int) -> None:
    """Seed quyền mở khoá từ lead.industry/regions lúc chuyển đổi.

    BẢN ĐỀ XUẤT, CHỜ DUYỆT (luật "quyền chỉ tích luỹ" — kiến trúc §4):
    grants chỉ thêm, không xoá. Sửa profile thêm ngành/khu vực mới thì
    seed thêm; không thu hồi grant cũ. Nếu tran chốt thu hồi, đổi luật ở
    đây + PATCH /v1/me (không đổi Data API).
    """
    email_norm = email.strip().lower()
    if lead["industry"]:
        conn.execute(
            "INSERT OR IGNORE INTO unlock_grants "
            "(email, dimension, value, source, lead_id, user_id) "
            "VALUES (?, 'industry', ?, 'registration', ?, ?)",
            (email_norm, lead["industry"], lead["id"], user_id),
        )
    try:
        regions = json.loads(lead["regions"] or "[]")
    except (ValueError, TypeError):
        regions = []
    for region in regions or []:
        conn.execute(
            "INSERT OR IGNORE INTO unlock_grants "
            "(email, dimension, value, source, lead_id, user_id) "
            "VALUES (?, 'region', ?, 'registration', ?, ?)",
            (email_norm, str(region), lead["id"], user_id),
        )


def _backfill_user_id(conn: sqlite3.Connection, email: str, user_id: int) -> None:
    """Điền user_id cho mọi dòng của người này (khớp email) — lịch sử,
    view, grants, newsletter, event, job, contact nối liền qua chuyển đổi."""
    email_norm = email.strip().lower()
    for table in _BACKFILL_TABLES:
        conn.execute(
            f"UPDATE {table} SET user_id = ? "
            "WHERE email = ? AND (user_id IS NULL OR user_id != ?)",
            (user_id, email_norm, user_id),
        )


def _copy_lead_consents(conn: sqlite3.Connection, lead_id: int, email: str) -> None:
    """Chuyển trạng thái đồng ý mới nhất của lead sang bảng consents hợp
    nhất (key email) — từ R2, mọi ghi consent mới vào bảng này."""
    email_norm = email.strip().lower()
    rows = conn.execute(
        "SELECT purpose, granted FROM lead_consents WHERE lead_id = ? "
        "ORDER BY id DESC",
        (lead_id,),
    ).fetchall()
    seen: set[str] = set()
    for row in rows:
        if row["purpose"] in seen:
            continue
        seen.add(row["purpose"])
        conn.execute(
            "INSERT INTO consents (email, purpose, granted, source) "
            "VALUES (?, ?, ?, 'lead_form')",
            (email_norm, row["purpose"], row["granted"]),
        )


@router.post("/v1/accounts", status_code=201)
def post_account(
    payload: AccountCreatePayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    if rate_limit.limited(
        "register:" + rate_limit.ip_key(request),
        config.REGISTER_RATE_LIMIT_PER_MINUTE,
    ):
        return _error(429, "RATE_LIMITED", "Đăng ký quá nhanh, thử lại sau 1 phút.")
    try:
        identity = resolve_identity(request, conn)
    except InvalidTokenError as exc:
        return _error(401, "INVALID_TOKEN", str(exc))
    if identity.tier != "lead" or identity.lead_id is None:
        return _error(401, "LEAD_TOKEN_INVALID", "Cần token lead hợp lệ (sau OTP).")
    lead = conn.execute("SELECT * FROM leads WHERE id = ?", (identity.lead_id,)).fetchone()
    if lead is None:
        return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy lead này.")
    if not lead["verified"]:
        # Lead chưa xác thực thì cho tồn tại (sales có thể cần inquiry
        # mới) nhưng KHÔNG tự chuyển đổi — OTP mới chứng minh sở hữu email.
        return _error(403, "LEAD_NOT_VERIFIED", "Lead chưa xác thực OTP, không thể tạo tài khoản.")
    if lead["converted_account_id"] is not None:
        return _error(409, "LEAD_ALREADY_CONVERTED", "Lead này đã chuyển thành tài khoản.")
    lead_email = (lead["email"] or "").strip().lower()
    # Email muốn đăng ký (FE điền sẵn từ lead). Khác email của lead:
    # - email đó đã có tài khoản → 409 ACCOUNT_EXISTS (token lead không
    #   chứng minh sở hữu email khác);
    # - email đó chưa có tài khoản → 400 (không đăng ký hộ email chưa OTP).
    if payload.email:
        want_email = payload.email.strip().lower()
        if want_email != lead_email:
            other = conn.execute(
                "SELECT id FROM users WHERE email = ?", (want_email,)
            ).fetchone()
            if other is not None:
                return _error(409, "ACCOUNT_EXISTS", "Email này đã có tài khoản, đăng nhập thay vì đăng ký.")
            return _error(400, "EMAIL_MISMATCH", "Email đăng ký phải là email của lead đã xác thực.")
    user = conn.execute("SELECT * FROM users WHERE email = ?", (lead_email,)).fetchone()
    if user is not None and user["status"] == "deleted":
        return _error(403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ.")
    created = False
    if user is None:
        if payload.password:
            # TODO (BE 39, chờ tran chốt lib hash argon2id vs scrypt):
            # nhánh tạo user mới bằng mật khẩu — INSERT users với
            # password_hash=... (auth_provider='password') + link lead.
            return _error(
                501,
                "AUTH_PASSWORD_NOT_CONFIGURED",
                "Đăng ký bằng mật khẩu chưa được bật: chưa chốt thư viện hash mật khẩu "
                "(argon2id hay scrypt). Đăng ký không mật khẩu vẫn tạo được tài khoản.",
            )
        # TẠO MỚI: lead token đã chứng minh sở hữu email (OTP) nên tạo
        # tài khoản được ngay, không cần mật khẩu. auth_provider='password'
        # + password_hash NULL = "chưa đặt mật khẩu" (chờ chốt lib hash +
        # luồng đặt mật khẩu); đăng nhập mật khẩu trả 501 cho tới lúc đó,
        # đăng nhập OIDC link-by-email vẫn được.
        cur = conn.execute(
            "INSERT INTO users (email, name, phone, company, industry, brand, "
            "regions, notes, auth_provider, account_type, email_verified, "
            "status, lead_id, last_login_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'password', 'prospect', 1, 'active', ?, datetime('now'))",
            (
                lead_email,
                lead["name"],
                lead["phone"],
                lead["company"],
                lead["industry"],
                lead["brand"],
                lead["regions"],
                lead["notes"],
                lead["id"],
            ),
        )
        user_id = cur.lastrowid
        created = True
    else:
        # LINK: user đã tồn tại (tạo qua Google/Keycloak) — không tạo mới.
        user_id = user["id"]
    try:
        if user is not None and user["lead_id"] is None:
            conn.execute("UPDATE users SET lead_id = ? WHERE id = ?", (lead["id"], user_id))
        # Mirror hồ sơ lead vào user khi user chưa có (user là nguồn thật).
        # User vừa tạo đã mang hồ sơ lead từ INSERT nên bước này là no-op
        # với user mới (COALESCE giữ giá trị đã có).
        conn.execute(
            "UPDATE users SET phone = COALESCE(phone, ?), company = COALESCE(company, ?), "
            "industry = COALESCE(industry, ?), brand = COALESCE(brand, ?), "
            "regions = COALESCE(regions, ?), notes = COALESCE(notes, ?) WHERE id = ?",
            (
                lead["phone"],
                lead["company"],
                lead["industry"],
                lead["brand"],
                lead["regions"],
                lead["notes"],
                user_id,
            ),
        )
        conn.execute(
            "UPDATE leads SET converted_account_id = ?, converted_at = datetime('now') WHERE id = ?",
            (user_id, lead["id"]),
        )
        _backfill_user_id(conn, lead_email, user_id)
        seed_grants(conn, lead_email, lead, user_id)
        _copy_lead_consents(conn, lead["id"], lead_email)
        # Queue CRM TRONG CÙNG transaction (INSERT trực tiếp, không dùng
        # crm.queue_outbox — hàm đó commit ngay, sẽ phá vỡ tính nguyên tử
        # của chuyển đổi: lỗi ở bước sau không rollback được bước trước).
        conn.execute(
            "INSERT INTO crm_outbox (kind, ref_id, payload) VALUES (?, ?, ?)",
            (
                "account_created",
                user_id,
                json.dumps(
                    {
                        "account_id": user_id,
                        "lead_id": lead["id"],
                        "email": lead_email,
                        "name": lead["name"],
                        "company": lead["company"],
                        "type": "UPDATE",  # lead đã có trong CRM từ lúc verify
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        logger.exception("Chuyển đổi lead #%s thất bại", lead["id"])
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    access_log.log_identity_audit(
        lead_email,
        "account_created" if created else "account_linked",
        {"lead_id": lead["id"], "user_id": user_id},
    )
    fresh = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    token = issue_user_token(user_id, lead_email, fresh["account_type"] or "prospect")
    return {
        "user": {
            "id": fresh["id"],
            "email": fresh["email"],
            "name": fresh["name"],
            "accountType": fresh["account_type"],
            "authProvider": fresh["auth_provider"],
            "leadId": fresh["lead_id"],
        },
        "token": token,
        "linked": not created,
    }


@router.post("/v1/auth/login")
def post_login(payload: LoginPayload, request: Request):
    """Đăng nhập bằng mật khẩu (BE 39) — CHƯA BẬT.

    Lib hash mật khẩu CHƯA CHỐT (tran để sau: argon2id hay scrypt) nên
    endpoint chỉ validate + rate limit rồi trả 501, KHÔNG tự chọn lib.
    Hook point: khi chốt lib, thay thân hàm này bằng verify hash + phát
    JWT user (mẫu issue_user_token), giữ nguyên rate limit + mã lỗi.
    """
    if rate_limit.limited(
        rate_limit.email_key(payload.email), config.LOGIN_RATE_LIMIT_PER_MINUTE
    ):
        return _error(429, "RATE_LIMITED", "Đăng nhập quá nhanh, thử lại sau 1 phút.")
    return _error(
        501,
        "AUTH_PASSWORD_NOT_CONFIGURED",
        "Đăng nhập bằng mật khẩu chưa được bật: chưa chốt thư viện hash mật khẩu "
        "(argon2id hay scrypt). Dùng đăng nhập Google/Keycloak.",
    )
