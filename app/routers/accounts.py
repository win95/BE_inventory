"""Đăng ký tài khoản từ lead (BE 40, ACC-01) + đăng nhập mật khẩu (BE 39).

POST /v1/accounts — chuyển đổi lead → user trong MỘT transaction: link
user theo email (không tạo trùng) + set converted + backfill user_id theo
email + seed grants + queue CRM account_created (UPDATE) + audit. Logic
chuyển đổi nằm ở app/accounts_service.py::convert_lead — endpoint này và
pipeline sau OTP verify (BE 40b) cùng gọi, không copy logic.

Đăng nhập mật khẩu dùng hash argon2id (tran chốt 30/11/2026, xem
app/passwords.py). Sai mật khẩu/không có tài khoản đều → 401
INVALID_CREDENTIALS (không lộ user tồn tại hay không); tài khoản chưa đặt
mật khẩu → 401 PASSWORD_NOT_SET.

Luật gộp (kiến trúc Lead↔User §5):
- Lead đã xác thực + chưa có user + có password → tạo user mới với
  password_hash (argon2id).
- Lead đã xác thực + chưa có user + không password → tạo tài khoản chưa
  đặt mật khẩu (password_hash NULL); đăng nhập mật khẩu trả 401
  PASSWORD_NOT_SET cho tới khi đặt mật khẩu (qua link kích hoạt).
- Lead đã xác thực + đã có user → LINK (200), không tạo mới.
- Lead chưa xác thực → 403 LEAD_NOT_VERIFIED (không tự chuyển đổi;
  OTP đã chứng minh sở hữu email mới được link).
- Gọi lại sau khi lead đã chuyển đổi (pipeline BE 40b đã chuyển lúc
  verify) → LŨY ĐẲNG: trả tài khoản đã có (linked:true), không 409.
  Kèm password thì ghi đè mật khẩu (đăng ký đặt mật khẩu sau verify).
  Tài khoản đã xoá → 403 ACCOUNT_DELETED (xoá là cuối cùng, NĐ 13).
"""

import logging
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from .. import access_log, config, db, passwords, rate_limit
from ..accounts_service import ConversionError, convert_lead
from ..data_api.tiers import InvalidTokenError, resolve_identity
from ..schemas import AccountCreatePayload, LoginPayload
from ..tokens import issue_user_token

logger = logging.getLogger("awing.backend.accounts")

router = APIRouter()


def _error(status: int, code: str, message: str, details: dict | None = None):
    body: dict = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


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
    if lead["converted_account_id"] is not None:
        # BE 40b: pipeline đã chuyển đổi lead lúc verify — endpoint này
        # lũy đẳng: gọi lại trả tài khoản đã có thay vì 409 (tránh tạo
        # trùng đã có convert_lead lo; /signup sau verify cần đường này
        # để đặt mật khẩu). Kèm password thì ghi đè mật khẩu hiện tại.
        user = conn.execute(
            "SELECT * FROM users WHERE id = ?", (lead["converted_account_id"],)
        ).fetchone()
        if user is None:
            return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy tài khoản đã chuyển đổi.")
        if user["status"] == "deleted":
            return _error(403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ.")
        if payload.password:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (passwords.hash_password(payload.password), user["id"]),
            )
            conn.commit()
            user = conn.execute(
                "SELECT * FROM users WHERE id = ?", (user["id"],)
            ).fetchone()
        token = issue_user_token(
            user["id"], lead_email, user["account_type"] or "prospect"
        )
        return {
            "user": {
                "id": user["id"],
                "email": user["email"],
                "name": user["name"],
                "accountType": user["account_type"],
                "authProvider": user["auth_provider"],
                "leadId": user["lead_id"],
            },
            "token": token,
            "linked": True,
        }
    pw_hash = (
        passwords.hash_password(payload.password) if payload.password else None
    )
    try:
        # Chuyển đổi thủ công: email_verified=True (lead token đã chứng
        # minh sở hữu email qua OTP); khác pipeline BE 40b (tạo xong vẫn
        # chờ click link kích hoạt mới thành True).
        fresh, created = convert_lead(conn, lead, password_hash=pw_hash)
    except ConversionError as exc:
        return _error(exc.status, exc.code, exc.message)
    except Exception:
        return _error(500, "INTERNAL_ERROR", "Lỗi hệ thống, thử lại sau.")
    access_log.log_identity_audit(
        lead_email,
        "account_created" if created else "account_linked",
        {"lead_id": lead["id"], "user_id": fresh["id"]},
    )
    token = issue_user_token(fresh["id"], lead_email, fresh["account_type"] or "prospect")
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
def post_login(
    payload: LoginPayload,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    """Đăng nhập bằng mật khẩu (BE 39) — hash argon2id.

    Không lộ user tồn tại hay không: email chưa có tài khoản, tài khoản
    đã xoá hay sai mật khẩu đều → 401 INVALID_CREDENTIALS. Tài khoản
    chưa đặt mật khẩu (password_hash NULL — tạo bằng OIDC hoặc chưa kích
    hoạt) → 401 PASSWORD_NOT_SET. Không kiểm tra email_verified: tài
    khoản pipeline tạo ra đăng nhập được bằng mật khẩu ngẫu nhiên ngay cả
    khi chưa click link kích hoạt (quyết định tran 30/11/2026).
    """
    # Key có tiền tố "login:" — các POST công khai khác (lead/contact/
    # newsletter/đăng ký sự kiện) cũng giới hạn theo email nhưng CHUNG
    # key "email:<addr>" (mẫu cũ R1); login đếm riêng để lần tạo lead
    # không ăn mất lượt đăng nhập của user vừa verify xong (pipeline
    # BE 40b: tạo lead → đăng nhập ngay bằng mật khẩu ngẫu nhiên).
    if rate_limit.limited(
        "login:" + rate_limit.email_key(payload.email),
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
    ):
        return _error(429, "RATE_LIMITED", "Đăng nhập quá nhanh, thử lại sau 1 phút.")
    email_norm = payload.email.strip().lower()
    user = conn.execute(
        "SELECT * FROM users WHERE email = ?", (email_norm,)
    ).fetchone()
    if user is None or user["status"] == "deleted":
        return _error(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu chưa đúng.")
    if not user["password_hash"]:
        return _error(
            401,
            "PASSWORD_NOT_SET",
            "Tài khoản này chưa đặt mật khẩu — mở link kích hoạt trong email "
            "để đặt mật khẩu, hoặc đăng nhập bằng Google/Keycloak.",
        )
    if not passwords.verify_password(user["password_hash"], payload.password):
        return _error(401, "INVALID_CREDENTIALS", "Email hoặc mật khẩu chưa đúng.")
    conn.execute(
        "UPDATE users SET last_login_at = datetime('now') WHERE id = ?",
        (user["id"],),
    )
    conn.commit()
    token = issue_user_token(
        user["id"], user["email"], user["account_type"] or "prospect"
    )
    return {
        "user": {
            "id": user["id"],
            "email": user["email"],
            "name": user["name"],
            "accountType": user["account_type"],
            "authProvider": user["auth_provider"],
            "leadId": user["lead_id"],
        },
        "token": token,
    }
