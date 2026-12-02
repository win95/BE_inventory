"""Nhãn hiển thị + bảng lookup dạng DỮ LIỆU (khung §0).

Nguyên tắc (tran chốt 2026-11-30): mọi danh sách có thể thay đổi (loại
địa điểm, ngành, định dạng, tỉnh, nhãn metric...) lưu dưới dạng DỮ LIỆU
trong bảng dim/mapping — không hardcode tên/số lượng trong code.
- Nhãn hiển thị là mapping key -> label, MỘT chỗ duy nhất: bảng
  `data_labels` (dim, code, label_vi, label_en), seed từ
  scripts/data/data_labels.csv.
- Danh sách loại địa điểm = bảng `venue_types` (đã có từ R1);
  tỉnh = bảng `provinces`; định dạng = `ad_formats`; ngành =
  `industry_stats`. Thêm/bớt loại = INSERT/UPDATE bảng đó + nhãn,
  không sửa code/API.
- "Lượt tiếp cận" chỉ là NHÃN hiển thị của metric M1 `connections`
  (tran chốt 2026-11-30: giống "lượt kết nối", chỉ khác cách hiển thị).
  Key metric trong API không đổi.
"""

import csv
import logging
import re
import sqlite3
import unicodedata
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "scripts" / "data"

logger = logging.getLogger("awing.data_api.labels")


def _fold(text: str) -> str:
    """Gập dấu tiếng Việt + thường hóa (thuật toán fold không dấu dùng chung trước đây ở app/suggest.py, đã xoá)."""
    decomposed = unicodedata.normalize("NFD", (text or "").lower())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _norm(text: str) -> str:
    """Chuẩn hóa để so khớp alias: gập dấu, bỏ mọi ký tự không phải chữ/số."""
    return re.sub(r"[^a-z0-9]", "", _fold(text))


def _load_csv(name: str) -> list[dict]:
    path = DATA_DIR / name
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [row for row in csv.DictReader(f) if any((v or "").strip() for v in row.values())]


def ensure_seed(conn: sqlite3.Connection) -> None:
    """Seed bảng lookup từ file dữ liệu (idempotent — INSERT OR IGNORE).

    Gọi từ db.init_db(). Thiếu file thì bỏ qua lặng lẽ (label fallback
    về key, alias không có).
    """
    for row in _load_csv("data_labels.csv"):
        conn.execute(
            "INSERT OR IGNORE INTO data_labels (dim, code, label_vi, label_en) "
            "VALUES (?, ?, ?, ?)",
            (row["dim"], row["code"], row["label_vi"], row["label_en"]),
        )
    for row in _load_csv("province_aliases.csv"):
        conn.execute(
            "INSERT OR IGNORE INTO province_aliases (alias, province) VALUES (?, ?)",
            (row["alias"], row["province"]),
        )
    normalize_provinces(conn)
    # Backfill provinces.region từ provinces.csv (chỉ dòng đang NULL).
    for row in _load_csv("provinces.csv"):
        if row.get("region"):
            conn.execute(
                "UPDATE provinces SET region = ? WHERE province = ? "
                "AND (region IS NULL OR region = '')",
                (row["region"], row["province"]),
            )


def normalize_provinces(conn: sqlite3.Connection) -> int:
    """Đưa bảng `provinces` về 34 tỉnh/thành sau sắp xếp 2025 (NQ 202/2025/QH15).

    Danh sách chuẩn = scripts/data/provinces.csv. Dòng tên cũ (vd "Binh
    Duong", "Bien Hoa") gộp vào tỉnh mới theo province_aliases (venues
    cộng dồn, level lấy cao hơn) rồi xóa; tỉnh chuẩn còn thiếu thì thêm từ
    CSV. Idempotent. Gọi từ ensure_seed (khởi động) và ETL (_load_source)
    — fact cũ mang tên cũ được ETL ghi lại theo tên mới.
    Trả số dòng tên cũ đã gộp.
    """
    canonical = {row["province"]: row for row in _load_csv("provinces.csv")}
    if not canonical:
        return 0
    merged = 0
    rows = conn.execute("SELECT province, level, venues FROM provinces").fetchall()
    for prov, level, venues in rows:
        if prov in canonical:
            continue
        target = None
        hit = conn.execute(
            "SELECT province FROM province_aliases WHERE alias = ?", (prov.strip().lower(),)
        ).fetchone()
        if hit:
            target = hit[0]
        else:
            want = _norm(prov)
            for alias, p in conn.execute("SELECT alias, province FROM province_aliases"):
                if _norm(alias) == want:
                    target = p
                    break
        if target not in canonical:
            logger.warning("[DATA_API_PROVINCE] không map được tỉnh cũ %r — giữ nguyên.", prov)
            continue
        src = canonical[target]
        conn.execute(
            "INSERT OR IGNORE INTO provinces (province, level, venues, region) "
            "VALUES (?, ?, 0, ?)",
            (target, int(src.get("level") or 1), src.get("region") or None),
        )
        conn.execute(
            "UPDATE provinces SET venues = COALESCE(venues, 0) + ?, "
            "level = MAX(COALESCE(level, 1), ?) WHERE province = ?",
            (int(venues or 0), int(level or 1), target),
        )
        conn.execute("DELETE FROM provinces WHERE province = ?", (prov,))
        logger.info("[DATA_API_PROVINCE] gộp %r -> %r (venues %s).", prov, target, venues)
        merged += 1
    for prov, row in canonical.items():
        conn.execute(
            "INSERT OR IGNORE INTO provinces (province, level, venues, region) "
            "VALUES (?, ?, ?, ?)",
            (prov, int(row.get("level") or 1), int(row.get("venues") or 0),
             row.get("region") or None),
        )
    return merged


def label(conn: sqlite3.Connection, dim: str, code: str, locale: str = "vi") -> str:
    """Nhãn hiển thị của (dim, code); không có thì trả chính code."""
    col = "label_vi" if locale != "en" else "label_en"
    row = conn.execute(
        f"SELECT {col} FROM data_labels WHERE dim = ? AND code = ?",
        (dim, code),
    ).fetchone()
    if row and row[0]:
        return row[0]
    return code


def labels_for_dim(conn: sqlite3.Connection, dim: str, locale: str = "vi") -> list[dict]:
    """Toàn bộ (code, label) của một chiều — nguồn cho /v1/meta."""
    col = "label_vi" if locale != "en" else "label_en"
    rows = conn.execute(
        f"SELECT code, {col} FROM data_labels WHERE dim = ? ORDER BY code", (dim,)
    ).fetchall()
    return [{"code": r[0], "label": r[1]} for r in rows]


def resolve_province(conn: sqlite3.Connection, raw: str) -> str | None:
    """Tên vùng miền bất kỳ (vd lead.regions "TP.HCM") -> province code.

    Thứ tự: alias chính xác -> code gập dấu -> nhãn vi gập dấu.
    Không khớp thì None (kẻ gọi ghi log + bỏ qua giá trị đó).
    """
    if not raw or not str(raw).strip():
        return None
    want = _norm(str(raw))
    row = conn.execute(
        "SELECT province FROM province_aliases WHERE alias = ?",
        (str(raw).strip().lower(),),
    ).fetchone()
    if row:
        return row[0]
    # So khớp sau chuẩn hóa (bỏ dấu/cách/chấm): alias, code, nhãn vi.
    for alias, prov in conn.execute("SELECT alias, province FROM province_aliases").fetchall():
        if _norm(alias) == want:
            return prov
    for (code,) in conn.execute("SELECT province FROM provinces").fetchall():
        if _norm(code) == want:
            return code
    for code, lab in conn.execute(
        "SELECT code, label_vi FROM data_labels WHERE dim = 'province'"
    ).fetchall():
        if _norm(lab) == want or _norm(code) == want:
            return code
    return None
