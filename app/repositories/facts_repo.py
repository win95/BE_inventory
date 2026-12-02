"""Read-only repository — fact / agg (SELECT)."""

from __future__ import annotations

import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import AggNationalDaily, FactDailyMetrics


def latest_fact_date(session: Session) -> str | None:
    value = session.scalar(select(func.max(FactDailyMetrics.date)))
    if value is None:
        return None
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def asof_payload(session: Session) -> dict:
    """Ngày dữ liệu mới nhất — pipeline ngoài BE, không đọc etl_runs."""
    latest = latest_fact_date(session)
    return {"date": latest, "updated_at": None, "status": None}


def national_totals(session: Session, start: str, end: str) -> dict:
    row = session.execute(
        select(
            func.coalesce(func.sum(AggNationalDaily.connections), 0),
            func.coalesce(func.sum(AggNationalDaily.views), 0),
            func.coalesce(func.sum(AggNationalDaily.venues), 0),
            func.coalesce(func.sum(AggNationalDaily.partners), 0),
        ).where(AggNationalDaily.date.between(start, end))
    ).one()
    return {"connections": row[0], "views": row[1], "venues": row[2], "partners": row[3]}


def provinces_covered_on(session: Session, day: str) -> int:
    row = session.scalar(
        select(AggNationalDaily.provinces_covered).where(AggNationalDaily.date == day)
    )
    return int(row or 0)