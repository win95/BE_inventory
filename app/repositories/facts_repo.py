"""Read-only repository — fact / agg (SELECT)."""

from __future__ import annotations

import datetime

from sqlalchemy import Date, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..data_api.vn_tz import VN_TZ
from ..models import AggNationalDaily, FactDailyMetrics, FactHex, Province


async def latest_fact_date(session: AsyncSession) -> str | None:
    value = await session.scalar(select(func.max(FactDailyMetrics.date)))
    if value is None:
        return None
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def _stale_days() -> int:
    return config.DATA_STALE_DAYS


async def asof_payload(session: AsyncSession) -> dict:
    """asOf suy ra từ chính dữ liệu trong Postgres (BE không còn ETL/etl_runs).

    - date: ngày fact mới nhất (max fact_daily_metrics.date).
    - updated_at: pipeline ngoài BE không ghi thời điểm nạp, nên dùng mốc
      "dữ liệu tới hết ngày đó" (23:59:59 giờ VN) — FE chỉ hiển thị ngày.
    - status: "ok" khi ngày mới nhất không cũ hơn DATA_STALE_DAYS (mặc định
      2) ngày so với hôm nay (giờ VN), "stale" khi cũ hơn, "empty" khi chưa
      có dữ liệu. Không còn "reconcile_failed" (đối soát thuộc pipeline).
    """
    latest = await latest_fact_date(session)
    if latest is None:
        return {"date": None, "updated_at": None, "status": "empty"}
    today = datetime.datetime.now(VN_TZ).date()
    age = (today - datetime.date.fromisoformat(latest)).days
    return {
        "date": latest,
        "updated_at": f"{latest}T23:59:59+07:00",
        "status": "ok" if age <= _stale_days() else "stale",
    }


async def etl_status_payload(session: AsyncSession) -> dict:
    """Thay /v1/etl/status cũ: trạng thái dữ liệu từ asOf (không có lịch sử run)."""
    info = await asof_payload(session)
    return {
        "latest_fact_date": info["date"],
        "status": info["status"],
        "stale_after_days": _stale_days(),
        "source": "postgres",
        "runs": [],
    }


def _as_date(value) -> datetime.date:
    return value if isinstance(value, datetime.date) else datetime.date.fromisoformat(str(value))


async def national_totals(session: AsyncSession, start: str, end: str) -> dict:
    # Cột DATE: truyền date thật (chuỗi bị bind thành varchar -> "date >= varchar").
    start, end = _as_date(start), _as_date(end)
    row = (await session.execute(
        select(
            func.coalesce(func.sum(AggNationalDaily.connections), 0),
            func.coalesce(func.sum(AggNationalDaily.views), 0),
            func.coalesce(func.sum(AggNationalDaily.venues), 0),
            func.coalesce(func.sum(AggNationalDaily.partners), 0),
        ).where(AggNationalDaily.date.between(start, end))
    )).one()
    return {"connections": row[0], "views": row[1], "venues": row[2], "partners": row[3]}


async def provinces_covered_on(session: AsyncSession, day: str) -> int:
    row = await session.scalar(
        select(AggNationalDaily.provinces_covered).where(AggNationalDaily.date == _as_date(day))
    )
    return int(row or 0)


# --- Timeseries / breakdown / hexes (dời từ data_api/queries.py, wave 2B) ---
# Whitelist nội bộ (D-10): metric / bucket / chiều chỉ lấy từ dict/hàm dưới
# đây, không từ input thô — input đã qua normalize_* ở router trước khi
# tới đây (metric lạ -> KeyError như câu SQL gốc _METRIC_SQL[metric]).


def _metric_expr(metric: str):
    """Biểu thức SUM cho metric — đúng 5 key của _METRIC_SQL cũ."""
    if metric == "connections_per_venue":
        return func.sum(FactDailyMetrics.connections) * 1.0 / func.nullif(
            func.sum(FactDailyMetrics.venues), 0
        )
    column = {
        "connections": FactDailyMetrics.connections,
        "views": FactDailyMetrics.views,
        "venues": FactDailyMetrics.venues,
        "partners": FactDailyMetrics.partners,
    }[metric]
    return func.sum(column)


def _bucket_expr(granularity: str):
    """Bucket thời gian — đúng 3 literal SQLite cũ (queries.py:191,193):
    day = f.date; week = date_trunc('week', f.date::date)::date;
    month = to_char(f.date, 'YYYY-MM')."""
    if granularity == "day":
        return FactDailyMetrics.date
    if granularity == "week":
        return func.date_trunc("week", FactDailyMetrics.date).cast(Date)
    if granularity == "month":
        return func.to_char(FactDailyMetrics.date, "YYYY-MM")
    raise KeyError(granularity)


# Chiều breakdown cho phép: key -> cột (region JOIN provinces như SQL gốc).
BY_COLUMNS = {
    "venue_type": FactDailyMetrics.venue_type,
    "province": FactDailyMetrics.province,
    "region": Province.region,
}


def _fact_filters(stmt, start: str, end: str,
                  region=None, province=None, venue_type=None):
    """WHERE chung timeseries/breakdown: BETWEEN ngày + 3 lọc (thứ tự như SQL gốc)."""
    stmt = stmt.where(FactDailyMetrics.date.between(_as_date(start), _as_date(end)))
    if region is not None:
        stmt = stmt.where(Province.region == region)
    if province is not None:
        stmt = stmt.where(FactDailyMetrics.province == province)
    if venue_type is not None:
        stmt = stmt.where(FactDailyMetrics.venue_type == venue_type)
    return stmt


def _fact_join(stmt):
    return stmt.select_from(FactDailyMetrics).outerjoin(
        Province, Province.province == FactDailyMetrics.province
    )


async def timeseries_points(
    session: AsyncSession, metric: str, granularity: str,
    start: str, end: str,
    region: str | None = None, province: str | None = None,
    venue_type: str | None = None,
) -> list[dict]:
    """(period, value) cho 1 cửa sổ timeseries (kẻ gọi chạy 2 lần: kỳ này + kỳ trước).

    period là kiểu native của driver: date (day/week) hoặc 'YYYY-MM'
    (month) — PgRow cũ trả chuỗi 'YYYY-MM-DD' nên caller đổi date -> ISO.
    """
    bucket = _bucket_expr(granularity)
    stmt = select(bucket.label("period"), _metric_expr(metric).label("v"))
    stmt = _fact_join(stmt)
    stmt = _fact_filters(stmt, start, end, region, province, venue_type)
    stmt = stmt.group_by(bucket).order_by(bucket)
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]


async def breakdown_rows(
    session: AsyncSession, metric: str, by: str, split_by: str | None,
    start: str, end: str,
    region: str | None = None, province: str | None = None,
    venue_type: str | None = None,
) -> list[dict]:
    """Dòng breakdown {k1, k2?, v, c, ven} — ORDER BY v DESC như SQL gốc."""
    by_col = BY_COLUMNS[by]
    split_col = BY_COLUMNS[split_by] if split_by else None
    columns = [by_col.label("k1")]
    groups = [by_col]
    if split_col is not None:
        columns.append(split_col.label("k2"))
        groups.append(split_col)
    value = _metric_expr(metric)
    stmt = select(
        *columns,
        value.label("v"),
        func.sum(FactDailyMetrics.connections).label("c"),
        func.sum(FactDailyMetrics.venues).label("ven"),
    )
    stmt = _fact_join(stmt)
    stmt = _fact_filters(stmt, start, end, region, province, venue_type)
    stmt = stmt.group_by(*groups).order_by(desc(value))
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]


async def province_bubbles(session: AsyncSession, day: str) -> list[dict]:
    """Bong bóng tỉnh 1 ngày: {province, c, ven} ORDER BY c DESC (hexes guest)."""
    connections = func.sum(FactDailyMetrics.connections).label("c")
    stmt = (
        select(
            FactDailyMetrics.province,
            connections,
            func.sum(FactDailyMetrics.venues).label("ven"),
        )
        .where(FactDailyMetrics.date == _as_date(day))
        .group_by(FactDailyMetrics.province)
        .order_by(desc(connections))
    )
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]


async def hex_cells(
    session: AsyncSession, day: str, res: int,
    provinces: list[str] | None = None, province: str | None = None,
) -> list[dict]:
    """Ô H3 1 ngày: {h3_index, province, connections, venues} ORDER BY connections DESC."""
    stmt = select(
        FactHex.h3_index,
        FactHex.province,
        FactHex.connections,
        FactHex.venues,
    ).where(FactHex.date == _as_date(day), FactHex.res == res)
    if provinces is not None:
        stmt = stmt.where(FactHex.province.in_(provinces))
    if province is not None:
        stmt = stmt.where(FactHex.province == province)
    stmt = stmt.order_by(FactHex.connections.desc())
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]