"""Repo cho bảng region_mappings — ánh xạ miền 3 miền (Bac/Trung/Nam)
theo /v1/meta sang tên miền địa lý của ACM (region_name trong
acm_province_daily).

Bảng này là DATA (seed từ scripts/data/region_mappings.csv qua
services.seed.ensure_seed), không hardcode trong code. Đã kiểm chứng
2026-12-08 trên meta staging (34 tỉnh): Bắc = Đông Bắc Bộ 5 +
Tây Bắc Bộ 4 + Đồng bằng sông Hồng 6 = 15; Trung = Bắc Trung Bộ 5 +
Duyên hải Nam Trung Bộ 4 + Tây Nguyên 2 = 11; Nam = Đông Nam Bộ 3 +
Đồng bằng sông Cửu Long 5 = 8 — khớp số provinces của breakdown
by=region (15/8/11).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import RegionMapping


async def seed_mapping(session: AsyncSession, region: str, region_name: str) -> None:
    """INSERT OR IGNORE một cặp (region, region_name)."""
    stmt = pg_insert(RegionMapping).values(region=region, region_name=region_name)
    stmt = stmt.on_conflict_do_nothing(index_elements=["region", "region_name"])
    await session.execute(stmt)


async def names_for_region(session: AsyncSession, region: str) -> list[str]:
    """Tên miền địa lý của một miền (Bac/Trung/Nam), theo thứ tự seed."""
    stmt = (
        select(RegionMapping.region_name)
        .where(RegionMapping.region == region)
        .order_by(RegionMapping.region_name)
    )
    return [r for (r,) in (await session.execute(stmt)).all()]


async def all_mappings(session: AsyncSession) -> dict[str, list[str]]:
    """Toàn bộ mapping: {region: [region_name, ...]}."""
    stmt = (
        select(RegionMapping.region, RegionMapping.region_name)
        .order_by(RegionMapping.region, RegionMapping.region_name)
    )
    out: dict[str, list[str]] = {}
    for region, name in (await session.execute(stmt)).all():
        out.setdefault(region, []).append(name)
    return out
