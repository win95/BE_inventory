"""Gập dấu / chuẩn hoá chuỗi tiếng Việt (dùng chung)."""

from __future__ import annotations

import re
import unicodedata


def fold(text: str) -> str:
    """Gập dấu tiếng Việt + thường hoá (theo bản search.py)."""
    decomposed = unicodedata.normalize("NFD", text or "")
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    # Bỏ dấu gạch nối để "Wi-Fi" khớp token "wifi" (khớp chuỗi con).
    return stripped.replace("đ", "d").replace("Đ", "D").replace("-", "").lower()


def norm(text: str) -> str:
    """Chuẩn hoá để so khớp alias: gập dấu, bỏ mọi ký tự không phải chữ/số."""
    return re.sub(r"[^a-z0-9]", "", fold(text))
