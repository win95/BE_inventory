"""Service seed lookup (dời nguyên từ app/data_api/labels.py).

Chỉ chứa seed logic dời từ labels.py, không viết thêm:
- ensure_seed: seed data_labels + province_aliases + region_mappings từ
  CSV, rồi normalize_provinces, rồi backfill provinces.region.
- normalize_provinces: đưa bảng `provinces` về 34 tỉnh/thành sau sắp
  xếp 2025 (NQ 202/2025/QH15), idempotent.
- Gọi từ db.init_db(). Thiếu file CSV thì bỏ qua lặng lẽ (label
  fallback về key, alias không có).
- Service KHÔNG commit: db.init_db() commit sau khi gọi (như cũ).
"""

from __future__ import annotations

import csv
import logging
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from ..repositories import labels as labels_repo
from ..repositories import provinces as provinces_repo
from ..repositories import region_mappings as region_mappings_repo
from ..utils.fold import norm

DATA_DIR = Path(__file__).resolve().parent.parent.parent / "scripts" / "data"

logger = logging.getLogger("awing.services.seed")


def _load_csv(name: str) -> list[dict]:
    path = DATA_DIR / name
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [row for row in csv.DictReader(f) if any((v or "").strip() for v in row.values())]


async def ensure_seed(session: AsyncSession) -> None:
    """Seed bảng lookup từ file dữ liệu (idempotent — ON CONFLICT DO NOTHING)."""
    for row in _load_csv("data_labels.csv"):
        await labels_repo.seed_label(
            session, row["dim"], row["code"], row["label_vi"], row["label_en"]
        )
    for row in _load_csv("province_aliases.csv"):
        await provinces_repo.seed_alias(session, row["alias"], row["province"])
    for row in _load_csv("region_mappings.csv"):
        await region_mappings_repo.seed_mapping(
            session, row["region"], row["region_name"]
        )
    await normalize_provinces(session)
    # Backfill provinces.region từ provinces.csv (chỉ dòng đang NULL).
    for row in _load_csv("provinces.csv"):
        if row.get("region"):
            await provinces_repo.update_region_if_blank(
                session, row["province"], row["region"]
            )


async def normalize_provinces(session: AsyncSession) -> int:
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
    rows = await provinces_repo.list_all(session)
    for row in rows:
        prov, level, venues = row["province"], row["level"], row["venues"]
        if prov in canonical:
            continue
        target = None
        hit = await provinces_repo.get_alias_target(session, prov.strip().lower())
        if hit:
            target = hit
        else:
            want = norm(prov)
            for alias_row in await provinces_repo.list_aliases(session):
                if norm(alias_row["alias"]) == want:
                    target = alias_row["province"]
                    break
        if target not in canonical:
            logger.warning("[DATA_API_PROVINCE] không map được tỉnh cũ %r — giữ nguyên.", prov)
            continue
        src = canonical[target]
        await provinces_repo.upsert_province(
            session, target, int(src.get("level") or 1), 0, src.get("region") or None
        )
        await provinces_repo.merge_into(session, target, int(venues or 0), int(level or 1))
        await provinces_repo.delete_province(session, prov)
        logger.info("[DATA_API_PROVINCE] gộp %r -> %r (venues %s).", prov, target, venues)
        merged += 1
    for prov, row in canonical.items():
        await provinces_repo.upsert_province(
            session,
            prov,
            int(row.get("level") or 1),
            int(row.get("venues") or 0),
            row.get("region") or None,
        )
    return merged
