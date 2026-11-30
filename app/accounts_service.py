"""Chuyển đổi lead → tài khoản (dùng chung) + pipeline tạo tài khoản tự động.

Hai đường vào cùng gọi `convert_lead` (BE 40):
- `POST /v1/accounts` (thủ công): lead đã verify tự đăng ký bằng lead token.
- Pipeline sau OTP verify (BE 40b): tự động chạy khi lead xác thực xong.

Một người = một danh tính, email là khoá nghiệp vụ (kiến trúc Lead↔User
P1): create-or-link theo email trong MỘT transaction — link user, mirror
hồ sơ, đánh dấu lead đã chuyển, backfill user_id, seed grants, copy
consents, queue CRM `account_created` dạng UPDATE. Đồng bộ = 1 transaction
+ CRM qua `crm_outbox` (INSERT trực tiếp — `crm.queue_outbox` tự commit
nên không dùng trong transaction này).
"""

import datetime
import hashlib
import json
import logging
import secrets
import sqlite3

from . import access_log, config, db, email as email_mod, passwords

logger = logging.getLogger("awing.backend.accounts_service")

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


class ConversionError(Exception):
    """Lỗi chuyển đổi có mã lỗi API: endpoint bắt và trả đúng status/code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class ActivationTokenError(Exception):
    """Lỗi tra token kích hoạt: endpoint bắt và trả đúng status/code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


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


def convert_lead(
    conn: sqlite3.Connection,
    lead,
    *,
    password_hash: str | None = None,
    email_verified: bool = True,
) -> tuple[sqlite3.Row, bool]:
    """Chuyển đổi lead đã xác thực thành tài khoản (1 transaction).

    - Chưa có user với email lead → TẠO MỚI (auth_provider='password',
      `password_hash` truyền vào — None = "chưa đặt mật khẩu").
    - Đã có user → LINK (không tạo trùng, không đổi auth_provider).
      Nếu caller truyền `password_hash` (đăng ký thủ công kèm mật khẩu)
      thì ghi đè password_hash hiện tại — tài khoản pipeline tạo trước
      chỉ có mật khẩu ngẫu nhiên. Không truyền thì giữ nguyên mật khẩu
      của họ (pipeline link không đụng tới password_hash).
    - `email_verified`: False khi pipeline tạo (chờ click link kích hoạt
      mới thành True); True khi chuyển đổi thủ công qua /v1/accounts
      (lead token đã chứng minh sở hữu email qua OTP).
    Trả (user_row, created). Lỗi nghiệp vụ → ConversionError; lỗi hệ
    thống → rollback rồi raise lại cho caller xử lý.
    """
    lead_email = (lead["email"] or "").strip().lower()
    user = conn.execute(
        "SELECT * FROM users WHERE email = ?", (lead_email,)
    ).fetchone()
    if user is not None and user["status"] == "deleted":
        raise ConversionError(
            403, "ACCOUNT_DELETED", "Tài khoản này đã xoá, liên hệ hỗ trợ."
        )
    created = user is None
    try:
        if created:
            cur = conn.execute(
                "INSERT INTO users (email, name, phone, company, industry, brand, "
                "regions, notes, password_hash, auth_provider, account_type, "
                "email_verified, status, lead_id, last_login_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'password', 'prospect', ?, "
                "'active', ?, datetime('now'))",
                (
                    lead_email,
                    lead["name"],
                    lead["phone"],
                    lead["company"],
                    lead["industry"],
                    lead["brand"],
                    lead["regions"],
                    lead["notes"],
                    password_hash,
                    1 if email_verified else 0,
                    lead["id"],
                ),
            )
            user_id = cur.lastrowid
        else:
            user_id = user["id"]
            if password_hash is not None:
                # Đăng ký thủ công kèm mật khẩu: tài khoản pipeline tạo
                # trước đó chỉ có mật khẩu ngẫu nhiên — mật khẩu user vừa
                # chọn ghi đè. Lead token đã chứng minh sở hữu email qua
                # OTP nên người gọi là chủ tài khoản; link không bao giờ
                # chạy 2 lần cho 1 lead (đã chuyển đổi thì 409 trước khi
                # tới đây). Không đổi email_verified ở đây — chỉ click
                # link kích hoạt mới lật cờ đó (pipeline BE 40b).
                conn.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (password_hash, user_id),
                )
        if user is not None and user["lead_id"] is None:
            conn.execute(
                "UPDATE users SET lead_id = ? WHERE id = ?", (lead["id"], user_id)
            )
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
        raise
    fresh = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return fresh, created


def _activation_url(raw_token: str) -> str:
    frontend = (
        config.FRONTEND_ORIGINS[0] if config.FRONTEND_ORIGINS else "http://localhost:3000"
    )
    return f"{frontend}/account/activate?token={raw_token}"


def create_activation_token(conn: sqlite3.Connection, user_id: int) -> str:
    """Tạo token kích hoạt: trả token GỐC (chỉ caller này được thấy — gửi
    vào email rồi quên); DB chỉ lưu SHA-256 hash, hết hạn sau
    ACTIVATION_LINK_TTL_DAYS ngày, dùng 1 lần (cột used_at)."""
    raw = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw.encode()).hexdigest()
    expires = _now() + datetime.timedelta(days=config.ACTIVATION_LINK_TTL_DAYS)
    conn.execute(
        "INSERT INTO account_activation_tokens (user_id, token_hash, expires_at) "
        "VALUES (?, ?, ?)",
        (user_id, token_hash, expires.isoformat()),
    )
    conn.commit()
    return raw


def lookup_activation_token(
    conn: sqlite3.Connection, raw_token: str
) -> tuple[sqlite3.Row, sqlite3.Row]:
    """Tra token kích hoạt: trả (token_row, user_row). Token lạ → 404;
    đã dùng → 410 USED; hết hạn → 410 EXPIRED. Token gắn với đúng 1 user
    nên không kích hoạt hộ tài khoản khác được."""
    token_hash = hashlib.sha256((raw_token or "").encode()).hexdigest()
    row = conn.execute(
        "SELECT * FROM account_activation_tokens WHERE token_hash = ?",
        (token_hash,),
    ).fetchone()
    if row is None:
        raise ActivationTokenError(
            404, "ACTIVATION_TOKEN_NOT_FOUND", "Liên kết kích hoạt không đúng."
        )
    if row["used_at"] is not None:
        raise ActivationTokenError(
            410, "ACTIVATION_LINK_USED", "Liên kết này đã được dùng rồi."
        )
    if _now() > datetime.datetime.fromisoformat(row["expires_at"]):
        raise ActivationTokenError(
            410, "ACTIVATION_LINK_EXPIRED", "Liên kết kích hoạt đã hết hạn."
        )
    user = conn.execute(
        "SELECT * FROM users WHERE id = ?", (row["user_id"],)
    ).fetchone()
    if user is None:
        raise ActivationTokenError(
            404, "ACTIVATION_TOKEN_NOT_FOUND", "Liên kết kích hoạt không đúng."
        )
    return row, user


def consume_activation_token(
    conn: sqlite3.Connection, token_row, new_password_hash: str
) -> None:
    """Kích hoạt: email_verified=true + đặt mật khẩu mới + đánh dấu token
    đã dùng — 1 transaction (lỗi thì không đổi gì cả)."""
    conn.execute(
        "UPDATE users SET email_verified = 1, status = 'active', "
        "password_hash = ? WHERE id = ?",
        (new_password_hash, token_row["user_id"]),
    )
    conn.execute(
        "UPDATE account_activation_tokens SET used_at = ? WHERE id = ?",
        (_now().isoformat(), token_row["id"]),
    )
    conn.commit()


def run_account_pipeline(conn: sqlite3.Connection, lead_id: int) -> dict | None:
    """Pipeline tạo tài khoản tự động sau OTP verify (BE 40b).

    - Chưa có user với email lead → tạo tài khoản (mật khẩu ngẫu nhiên 12
      ký tự, hash argon2id), tạo token kích hoạt, gửi email gồm mật khẩu
      tạm thời + link kích hoạt. Tài khoản active ngay, email_verified=0
      (click link mới thành 1) — mật khẩu ngẫu nhiên đăng nhập được ngay
      cả khi chưa click link.
    - Đã có user → chỉ LINK (convert_lead), KHÔNG gửi email mật khẩu,
      KHÔNG ghi đè password_hash của họ.
    - Lead đã chuyển đổi rồi → không làm gì (None).
    Trả dict kết quả; mọi lỗi đều log + trả None (caller bọc try/except
    thêm một lớp — pipeline lỗi không được làm verify fail).
    """
    try:
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None or not lead["verified"]:
            return None
        if lead["converted_account_id"] is not None:
            return None
        lead_email = (lead["email"] or "").strip().lower()
        existing = conn.execute(
            "SELECT * FROM users WHERE email = ?", (lead_email,)
        ).fetchone()
        if existing is None:
            password = passwords.generate_random_password(12)
            pw_hash = passwords.hash_password(password)
            user_row, _created = convert_lead(
                conn, lead, password_hash=pw_hash, email_verified=False
            )
            raw_token = create_activation_token(conn, user_row["id"])
            url = _activation_url(raw_token)
            email_sent = email_mod.send_account_activation(
                lead_email, password, url, lead["language"] or "vi"
            )
            if not email_sent:
                # Tài khoản + token đã lưu — user chưa nhận được mật khẩu.
                # Chưa có endpoint gửi lại (follow-up): ghi lỗi rõ để xử
                # lý tay, không fail verify.
                logger.error(
                    "Pipeline lead #%s: tạo tài khoản %s xong nhưng gửi email "
                    "kích hoạt thất bại (EMAIL_PROVIDER=%s)",
                    lead_id, lead_email, config.EMAIL_PROVIDER,
                )
            access_log.log_identity_audit(
                lead_email,
                "account_created",
                {"lead_id": lead["id"], "user_id": user_row["id"], "pipeline": True},
            )
            return {
                "user_id": user_row["id"],
                "created": True,
                "email_sent": email_sent,
            }
        user_row, _created = convert_lead(conn, lead)
        access_log.log_identity_audit(
            lead_email,
            "account_linked",
            {"lead_id": lead["id"], "user_id": user_row["id"], "pipeline": True},
        )
        return {"user_id": user_row["id"], "created": False, "linked": True}
    except Exception:
        logger.exception("Pipeline tạo tài khoản cho lead #%s thất bại", lead_id)
        return None
