"""Read-only repository — fact / agg (SELECT)."""

from __future__ import annotations

import datetime
import os

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..data_api.vn_tz import VN_TZ
from ..models import AggNationalDaily, FactDailyMetrics


def latest_fact_date(session: Session) -> str | None:
    value = session.scalar(select(func.max(FactDailyMetrics.date)))
    if value is None:
        return None
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def _stale_days() -> int:
    try:
        return max(0, int(os.environ.get("DATA_STALE_DAYS", "2")))
    except ValueError:
        return 2


def asof_payload(session: Session) -> dict:
    """asOf suy ra từ chính dữ liệu trong Postgres (BE không còn ETL/etl_runs).

    - date: ngày fact mới nhất (max fact_daily_metrics.date).
    - updated_at: pipeline ngoài BE không ghi thời điểm nạp, nên dùng mốc
      "dữ liệu tới hết ngày đó" (23:59:59 giờ VN) — FE chỉ hiển thị ngày.
    - status: "ok" khi ngày mới nhất không cũ hơn DATA_STALE_DAYS (mặc định
      2) ngày so với hôm nay (giờ VN), "stale" khi cũ hơn, "empty" khi chưa
      có dữ liệu. Không còn "reconcile_failed" (đối soát thuộc pipeline).
    """
    latest = latest_fact_date(session)
    if latest is None:
        return {"date": None, "updated_at": None, "status": "empty"}
    today = datetime.datetime.now(VN_TZ).date()
    age = (today - datetime.date.fromisoformat(latest)).days
    return {
        "date": latest,
        "updated_at": f"{latest}T23:59:59+07:00",
        "status": "ok" if age <= _stale_days() else "stale",
    }


def etl_status_payload(session: Session) -> dict:
    """Thay /v1/etl/status cũ: trạng thái dữ liệu từ asOf (không có lịch sử run)."""
    info = asof_payload(session)
    return {
        "latest_fact_date": info["date"],
        "status": info["status"],
        "stale_after_days": _stale_days(),
        "source": "postgres",
        "runs": [],
    }


def _as_date(value) -> datetime.date:
    return value if isinstance(value, datetime.date) else datetime.date.fromisoformat(str(value))


def national_totals(session: Session, start: str, end: str) -> dict:
    # Cột DATE: truyền date thật (chuỗi bị bind thành varchar -> "date >= varchar").
    start, end = _as_date(start), _as_date(end)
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
        select(AggNationalDaily.provinces_covered).where(AggNationalDaily.date == _as_date(day))
    )
    return int(row or 0)