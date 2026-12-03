"""Read-only dims cho /v1/meta."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AdFormat, IndustryStat, Province, VenueType


def list_venue_types(session: Session):
    return session.execute(
        select(VenueType.type, VenueType.count).order_by(VenueType.count.desc())
    ).all()


def list_provinces(session: Session):
    return session.execute(
        select(Province.province, Province.region, Province.venues).order_by(
            Province.venues.desc()
        )
    ).all()


def list_industries(session: Session):
    return session.scalars(select(IndustryStat.industry).order_by(IndustryStat.industry)).all()


def list_ad_formats(session: Session):
    return session.scalars(select(AdFormat.name).order_by(AdFormat.name)).all()


def venue_type_exists(session: Session, venue_type: str) -> bool:
    """Loại địa điểm có trong bảng dim không (params.normalize_venue_type)."""
    return (
        session.execute(
            select(VenueType.type).where(VenueType.type == venue_type)
        ).first()
        is not None
    )


def province_region(session: Session, province: str) -> str | None:
    """region của 1 tỉnh — lookup N+1 ở hexes (giữ nguyên hành vi, chỉ dời code)."""
    return session.scalar(
        select(Province.region).where(Province.province == province)
    )


def provinces_in_region(session: Session, region: str) -> list[str]:
    """Mã tỉnh thuộc 1 miền (hexes res 7/8 lọc theo region)."""
    return list(
        session.scalars(
            select(Province.province).where(Province.region == region)
        ).all()
    )