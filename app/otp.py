"""OTP xác thực email (BE 12, LEAD-01).

Mã 6 số, hiệu lực OTP_TTL_MINUTES (mặc định 10 phút), tối đa
OTP_MAX_ATTEMPTS lần thử sai (mặc định 5). Mã chỉ lưu dạng SHA-256 (muối
bằng JWT_SECRET + lead_id) — không bao giờ lưu mã gốc, kể cả trong log.
Gửi lại mã sẽ vô hiệu mã cũ chưa dùng.
"""

import datetime
import hashlib
import hmac
import secrets

from .core import config
from .core.constants import OTP_CODE_LENGTH, OTP_CODE_MODULUS
from .pg_conn import PgConnection
from .repositories import otps as otps_repo
from .utils.time import as_aware, now


def generate_code() -> str:
    return f"{secrets.randbelow(OTP_CODE_MODULUS):0{OTP_CODE_LENGTH}d}"


def hash_code(lead_id: int, code: str) -> str:
    material = f"{lead_id}:{code}:{config.JWT_SECRET}".encode()
    return hashlib.sha256(material).hexdigest()


def create_otp(conn: PgConnection, lead_id: int) -> str:
    """Tạo mã mới, vô hiệu mã cũ chưa dùng của lead này. Trả mã gốc (chỉ
    caller này được thấy — ghi log email giả lập xong thì quên)."""
    code = generate_code()
    expires = now() + datetime.timedelta(minutes=config.OTP_TTL_MINUTES)
    session = conn.session
    otps_repo.invalidate_unused(session, lead_id)
    otps_repo.create(session, lead_id, hash_code(lead_id, code), expires)
    conn.commit()
    return code


def verify_otp(conn: PgConnection, lead_id: int, code: str) -> tuple[str, int]:
    """Kiểm tra mã. Trả (trạng_thái, số_lần_thử_còn_lại).
    Trạng thái: 'ok' | 'wrong' | 'expired' | 'not_found' | 'locked'."""
    session = conn.session
    row = otps_repo.latest_unused(session, lead_id)
    if row is None:
        return "not_found", 0
    if now() > as_aware(row["expires_at"]):
        return "expired", 0
    if row["attempts"] >= config.OTP_MAX_ATTEMPTS:
        return "locked", 0
    attempts = row["attempts"] + 1
    otps_repo.bump_attempts(session, row["id"], attempts)
    if hmac.compare_digest(hash_code(lead_id, code), row["code_hash"]):
        otps_repo.mark_used(session, row["id"])
        conn.commit()
        return "ok", 0
    conn.commit()
    return "wrong", max(0, config.OTP_MAX_ATTEMPTS - attempts)


def last_otp_created_at(conn: PgConnection, lead_id: int) -> datetime.datetime | None:
    created_at = otps_repo.last_created_at(conn.session, lead_id)
    if created_at is None:
        return None
    return as_aware(created_at)


def otp_count_today(conn: PgConnection, lead_id: int) -> int:
    return otps_repo.count_today(conn.session, lead_id)
