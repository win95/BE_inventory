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

from sqlalchemy.ext.asyncio import AsyncSession

from .core import config
from .core.constants import OTP_CODE_LENGTH, OTP_CODE_MODULUS
from .repositories import otps as otps_repo
from .utils.time import as_aware, now


def generate_code() -> str:
    return f"{secrets.randbelow(OTP_CODE_MODULUS):0{OTP_CODE_LENGTH}d}"


def hash_code(lead_id: int, code: str) -> str:
    material = f"{lead_id}:{code}:{config.JWT_SECRET}".encode()
    return hashlib.sha256(material).hexdigest()


async def create_otp(session: AsyncSession, lead_id: int) -> str:
    """Tạo mã mới, vô hiệu mã cũ chưa dùng của lead này. Trả mã gốc (chỉ
    caller này được thấy — ghi log email giả lập xong thì quên)."""
    code = generate_code()
    expires = now() + datetime.timedelta(minutes=config.OTP_TTL_MINUTES)
    await otps_repo.invalidate_unused(session, lead_id)
    await otps_repo.create(session, lead_id, hash_code(lead_id, code), expires)
    await session.commit()
    return code


async def verify_otp(session: AsyncSession, lead_id: int, code: str) -> tuple[str, int]:
    """Kiểm tra mã. Trả (trạng_thái, số_lần_thử_còn_lại).
    Trạng thái: 'ok' | 'wrong' | 'expired' | 'not_found' | 'locked'."""
    row = await otps_repo.latest_unused(session, lead_id)
    if row is None:
        return "not_found", 0
    if now() > as_aware(row["expires_at"]):
        return "expired", 0
    if row["attempts"] >= config.OTP_MAX_ATTEMPTS:
        return "locked", 0
    attempts = row["attempts"] + 1
    await otps_repo.bump_attempts(session, row["id"], attempts)
    if hmac.compare_digest(hash_code(lead_id, code), row["code_hash"]):
        await otps_repo.mark_used(session, row["id"])
        await session.commit()
        return "ok", 0
    await session.commit()
    return "wrong", max(0, config.OTP_MAX_ATTEMPTS - attempts)


async def last_otp_created_at(session: AsyncSession, lead_id: int) -> datetime.datetime | None:
    created_at = await otps_repo.last_created_at(session, lead_id)
    if created_at is None:
        return None
    return as_aware(created_at)


async def otp_count_today(session: AsyncSession, lead_id: int) -> int:
    return await otps_repo.count_today(session, lead_id)
