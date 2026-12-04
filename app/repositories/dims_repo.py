"""Read-only dims cho /v1/meta."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import AdFormat, IndustryStat, Province, VenueType


async def list_venue_types(session: AsyncSession):
    return (await session.execute(
        select(VenueType.type, VenueType.count).order_by(VenueType.count.desc())
    )).all()


async def list_provinces(session: AsyncSession):
    return (await session.execute(
        select(Province.province, Province.region, Province.venues).order_by(
            Province.venues.desc()
        )
    )).all()


async def list_industries(session: AsyncSession):
    return (await session.scalars(select(IndustryStat.industry).order_by(IndustryStat.industry))).all()


async def list_ad_formats(session: AsyncSession):
    return (await session.scalars(select(AdFormat.name).order_by(AdFormat.name))).all()


async def venue_type_exists(session: AsyncSession, venue_type: str) -> bool:
    """Loại địa điểm có trong bảng dim không (params.normalize_venue_type)."""
    return (
        (await session.execute(
            select(VenueType.type).where(VenueType.type == venue_type)
        )).first()
        is not None
    )


async def province_region(session: AsyncSession, province: str) -> str | None:
    """region của 1 tỉnh — lookup N+1 ở hexes (giữ nguyên hành vi, chỉ dời code)."""
    return await session.scalar(
        select(Province.region).where(Province.province == province)
    )


async def provinces_in_region(session: AsyncSession, region: str) -> list[str]:
    """Mã tỉnh thuộc 1 miền (hexes res 7/8 lọc theo region)."""
    return list(
        (await session.scalars(
            select(Province.province).where(Province.region == region)
        )).all()
    )