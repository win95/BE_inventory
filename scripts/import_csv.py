"""Nhập dim mẫu vào Postgres (schema awing) từ scripts/data/.

Cách dùng:
    python scripts/import_csv.py [--db awing.db] [ten-bang ...]

Số liệu trong các CSV lấy theo trang mẫu AWING trên Figma, nhất quán với
nhau (vd. tổng venues của provinces = 10.953). Mặc định mỗi lần chạy chèn
thêm hoặc ghi đè theo khóa chính của bảng; các bảng trong REPLACE_TABLES
được định nghĩa trọn vẹn trong CSV nên nhập là thay toàn bộ (xóa rồi nhập
lại) để dòng cũ đổi tên/khóa không thành rác. Chạy lại nhiều lần đều an toàn.
"""

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402

TABLES = {
    "provinces": ("province,level,venues,region", "province"),
    "venue_types": ("type,count", "type"),
    "ad_formats": ("name,metric_label,metric_value,duration_seconds,description", "name"),
    "industry_stats": ("industry,engagement,reach,impressions", "industry"),
}

# Các bảng này được định nghĩa trọn vẹn trong CSV — nhập là thay toàn bộ
# (xóa rồi nhập lại) để dòng cũ đổi tên/khóa không còn sót lại thành rác.
REPLACE_TABLES = {"provinces", "industry_stats", "ad_formats"}


def import_table(conn, data_dir: Path, table: str) -> int:
    columns, _ = TABLES[table]
    path = data_dir / f"{table}.csv"
    if not path.exists():
        print(f"  - {table}: không có file {path.name}, bỏ qua")
        return 0
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = [row for row in reader if any((v or "").strip() for v in row.values())]
    if not rows:
        print(f"  - {table}: file rỗng (chỉ có header), bỏ qua")
        return 0
    cols = [c.strip() for c in columns.split(",")]
    placeholders = ", ".join("?" for _ in cols)
    if table in REPLACE_TABLES:
        conn.execute(f"DELETE FROM {table}")
    sql = f"INSERT OR REPLACE INTO {table} ({columns}) VALUES ({placeholders})"
    # sql_adapt + ON CONFLICT trong app.sql_adapt (qua conn.execute)
    conn.executemany(sql, [[row.get(c, "") or None for c in cols] for row in rows])
    conn.commit()
    print(f"  - {table}: đã nhập {len(rows)} dòng")
    return len(rows)


def main() -> None:
    db.init_db()
    args = [a for a in sys.argv[1:] if not a.startswith("--db")]
    tables = args or list(TABLES)
    unknown = [t for t in tables if t not in TABLES]
    if unknown:
        print(f"Bảng không rõ: {', '.join(unknown)} (có: {', '.join(TABLES)})")
        raise SystemExit(1)
    conn = db.connect()
    try:
        total = 0
        for table in tables:
            total += import_table(conn, Path(__file__).parent / "data", table)
        print(f"Xong: {total} dòng đã nhập (DATABASE_URL)")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
