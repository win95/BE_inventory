"""Mật khẩu: hash argon2id + sinh mật khẩu ngẫu nhiên (pipeline BE 40b).

Lib hash tran CHỐT 2026-11-30 21:29: **argon2id qua argon2-cffi**
(không phải scrypt). Dùng `PasswordHasher` mặc định của lib — params mặc
định của argon2-cffi 25.x: argon2id, time_cost=3, memory_cost=65536
(64 MiB), parallelism=4, hash_len=32, salt_len=16. Hash tự mang params
trong chuỗi `$argon2id$v=19$...` nên đổi params sau này vẫn verify được
hash cũ (không cần migration hash).
"""

import secrets
import string

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_PH = PasswordHasher()

# Mật khẩu ngẫu nhiên pipeline gửi qua email: chữ + số, không ký tự đặc
# biệt (tránh lỗi gõ tay / copy từ email client).
_ALPHABET = string.ascii_letters + string.digits


def hash_password(password: str) -> str:
    """Hash mật khẩu bằng argon2id. Trả chuỗi hash (tự mang salt + params)."""
    return _PH.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """True khi mật khẩu khớp hash. Hash None/lạ/sai đều → False (không
    raise — login chỉ cần biết đúng/sai, không lộ lý do)."""
    if not password_hash:
        return False
    try:
        return bool(_PH.verify(password_hash, password))
    except (VerificationError, InvalidHashError):
        return False


def generate_random_password(length: int = 12) -> str:
    """Mật khẩu ngẫu nhiên `length` ký tự chữ+số (module `secrets`)."""
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))
