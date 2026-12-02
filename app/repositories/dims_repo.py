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