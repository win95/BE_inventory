"""Read-only repository — bảng acm_* đã đồng bộ từ ACM (Phase 1.5 rewire).

Nguồn đọc duy nhất của /v1/* sau rewire: các bảng acm_* trong DATABASE_URL
(đồng bộ từ ACMBASE_URL bằng 7 function reporting.*, xem
app/repositories/acm_functions.py + app/services/acm_sync.py).
Không dùng text()/raw SQL — chỉ ORM Core như facts_repo/dims_repo.

Quy ước trả về theo app/repositories/_common.py: 1 dòng -> dict|None,
nhiều dòng -> list[dict], đếm -> int. '' (chuỗi rỗng) ở khóa chính
business_category/mien là NULL phía function (sync ghi '' vì PK không
chứa NULL) — repo map '' lại thành None ở các hàm breakdown/meta.

Giới hạn nguồn (quyết định rewire, xem app/data_api/queries.py):
- Chỉ có views (lượt xem) theo ngày + places (địa điểm đã tạo tới cuối
  kỳ, kể cả không chạy QC) + partners distinct theo cửa sổ KPI.
  KHÔNG có connections / venues-theo-ngày / connections_per_venue / H3.
- places là SỐ TỒN (stock) cuối kỳ, không cộng dồn theo ngày: breakdown
  theo cửa sổ lấy places ở NGÀY CUỐI cửa sổ, views thì cộng theo ngày.
- partners cũng là số distinct: chỉ lấy từ acm_kpi_window (cửa sổ
  30/90/365 đã sync), không cộng từ bảng daily (workspace ở nhiều tỉnh
  sẽ bị đếm trùng).
"""

from __future__ import annotations

import datetime

from sqlalchemy import Date, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..data_api.vn_tz import VN_TZ
from ..models import (
    AcmCategoryDaily,
    AcmKpiWindow,
    AcmProvinceDaily,
    AcmTimeseriesDaily,
)
from ._common import get_dict

# Chiều breakdown cho phép (giữ whitelist như facts_repo.BY_COLUMNS).
BY_COLUMNS = ("venue_type", "province", "region")


def _as_date(value) -> datetime.date:
    return value if isinstance(value, datetime.date) else datetime.date.fromisoformat(str(value))


def _empty_to_none(value: str | None) -> str | None:
    """'' phía sync == NULL phía function -> None khi trả về."""
    return value or None


async def latest_date(session: AsyncSession) -> str | None:
    """Ngày dữ liệu mới nhất = max period_date ở acm_timeseries_daily."""
    value = await session.scalar(select(func.max(AcmTimeseriesDaily.period_date)))
    if value is None:
        return None
    if isinstance(value, datetime.date):
        return value.isoformat()
    return str(value)


def _stale_days() -> int:
    return config.DATA_STALE_DAYS


async def asof_payload(session: AsyncSession) -> dict:
    """asOf suy từ ngày sync mới nhất — cùng shape với facts_repo.asof_payload."""
    latest = await latest_date(session)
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
    """Trạng thái dữ liệu cho GET /v1/etl/status (thay facts_repo)."""
    info = await asof_payload(session)
    return {
        "latest_fact_date": info["date"],
        "status": info["status"],
        "stale_after_days": _stale_days(),
        "source": "postgres",
        "runs": [],
    }


async def views_total(session: AsyncSession, start: str, end: str) -> int:
    """Tổng views toàn quốc trong [start, end] (cộng theo ngày)."""
    value = await session.scalar(
        select(func.coalesce(func.sum(AcmTimeseriesDaily.views), 0)).where(
            AcmTimeseriesDaily.period_date.between(_as_date(start), _as_date(end))
        )
    )
    return int(value or 0)


async def kpi_window(
    session: AsyncSession, window_days: int, as_of: str
) -> dict | None:
    """1 dòng acm_kpi_window (window_days, as_of) — None khi chưa sync cửa sổ đó."""
    return await get_dict(
        session,
        select(AcmKpiWindow).where(
            AcmKpiWindow.window_days == window_days,
            AcmKpiWindow.as_of == _as_date(as_of),
        ),
    )


async def places_on(session: AsyncSession, day: str) -> int:
    """Tổng places cuối ngày (cộng theo tỉnh — mỗi địa điểm thuộc 1 tỉnh)."""
    value = await session.scalar(
        select(func.coalesce(func.sum(AcmProvinceDaily.places), 0)).where(
            AcmProvinceDaily.day == _as_date(day)
        )
    )
    return int(value or 0)


async def provinces_covered_on(session: AsyncSession, day: str) -> int:
    """Số tỉnh có số liệu trong ngày (views > 0 hoặc places > 0).

    fn_reach_by_province trả đủ 34 tỉnh, tỉnh không số liệu = 0, nên
    phải lọc — đếm thô số dòng sẽ luôn ra 34.
    """
    value = await session.scalar(
        select(func.count()).where(
            AcmProvinceDaily.day == _as_date(day),
            (AcmProvinceDaily.views > 0) | (AcmProvinceDaily.places > 0),
        )
    )
    return int(value or 0)


def _bucket_expr(granularity: str, date_col):
    """Bucket thời gian — cùng 3 literal với facts_repo._bucket_expr
    (day = ngày; week = date_trunc('week') bắt đầu thứ Hai;
    month = 'YYYY-MM')."""
    if granularity == "day":
        return date_col
    if granularity == "week":
        return func.date_trunc("week", date_col).cast(Date)
    if granularity == "month":
        return func.to_char(date_col, "YYYY-MM")
    raise KeyError(granularity)


async def timeseries_views(
    session: AsyncSession, granularity: str, start: str, end: str,
    province_codes: list[str] | None = None, province: str | None = None,
    business_category: str | None = None,
) -> list[dict]:
    """(period, v) views cho 1 cửa sổ — caller chạy 2 lần (kỳ này + kỳ trước).

    Chọn bảng theo lọc (chỉ 1 lọc có hiệu lực — joint tỉnh×loại không
    có bảng views, queries.py chặn trước khi tới đây):
    - business_category -> acm_category_daily
    - province / province_codes (lọc region đã resolve ra mã tỉnh ở
      queries.py qua app DB) -> acm_province_daily
    - không lọc -> acm_timeseries_daily (tổng toàn quốc)
    period là kiểu native của driver: date (day/week) hoặc 'YYYY-MM'.
    """
    start_d, end_d = _as_date(start), _as_date(end)
    if business_category is not None:
        table, date_col = AcmCategoryDaily, AcmCategoryDaily.day
        extra = [AcmCategoryDaily.business_category == business_category]
    elif province is not None or province_codes is not None:
        table, date_col = AcmProvinceDaily, AcmProvinceDaily.day
        extra = []
        if province is not None:
            extra.append(AcmProvinceDaily.province_code == province)
        if province_codes is not None:
            extra.append(AcmProvinceDaily.province_code.in_(province_codes))
    else:
        table, date_col = AcmTimeseriesDaily, AcmTimeseriesDaily.period_date
        extra = []
    bucket = _bucket_expr(granularity, date_col)
    stmt = (
        select(bucket.label("period"), func.sum(table.views).label("v"))
        .where(date_col.between(start_d, end_d), *extra)
        .group_by(bucket)
        .order_by(bucket)
    )
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]


async def breakdown_views(
    session: AsyncSession, by: str, start: str, end: str,
    province_codes: list[str] | None = None, province: str | None = None,
    business_category: str | None = None,
) -> list[dict]:
    """Dòng breakdown {k1, v, places} — ORDER BY v DESC.

    - v = tổng views trong [start, end] (cộng theo ngày).
    - places = places ở NGÀY CUỐI cửa sổ (số tồn, không cộng theo ngày);
      nhóm có views nhưng không có dòng places ngày cuối thì places = 0.
    - by=province -> acm_province_daily (group province_code);
      by=venue_type -> acm_category_daily (group business_category);
      by=region -> acm_province_daily group theo mien (cột mien có sẵn
      theo từng tỉnh, nên lọc region/province resolve qua mã tỉnh app DB
      mà không cần giả định từ vựng mien của ACM — C4 chưa chốt; bảng
      acm_mien_daily tổng hợp sẵn cùng số này nên không cần đọc riêng).
    - k1 '' -> None (NULL phía function).
    """
    start_d, end_d = _as_date(start), _as_date(end)
    if by == "venue_type":
        table, date_col, key_col = (
            AcmCategoryDaily, AcmCategoryDaily.day, AcmCategoryDaily.business_category,
        )
        extra = []
        if business_category is not None:
            extra.append(AcmCategoryDaily.business_category == business_category)
    elif by == "region":
        table, date_col, key_col = (
            AcmProvinceDaily, AcmProvinceDaily.day, AcmProvinceDaily.mien,
        )
        extra = []
        if province is not None:
            extra.append(AcmProvinceDaily.province_code == province)
        if province_codes is not None:
            extra.append(AcmProvinceDaily.province_code.in_(province_codes))
    elif by == "province":
        table, date_col, key_col = (
            AcmProvinceDaily, AcmProvinceDaily.day, AcmProvinceDaily.province_code,
        )
        extra = []
        if province is not None:
            extra.append(AcmProvinceDaily.province_code == province)
        if province_codes is not None:
            extra.append(AcmProvinceDaily.province_code.in_(province_codes))
    else:
        raise KeyError(by)
    views_stmt = (
        select(key_col.label("k1"), func.sum(table.views).label("v"))
        .where(date_col.between(start_d, end_d), *extra)
        .group_by(key_col)
    )
    views_rows = {
        _empty_to_none(r["k1"]): int(r["v"] or 0)
        for r in (await session.execute(views_stmt)).mappings().all()
    }
    places_stmt = (
        select(key_col.label("k1"), func.sum(table.places).label("places"))
        .where(date_col == end_d, *extra)
        .group_by(key_col)
    )
    places_rows = {
        _empty_to_none(r["k1"]): int(r["places"] or 0)
        for r in (await session.execute(places_stmt)).mappings().all()
    }
    out = [
        {"k1": k1, "v": v, "places": places_rows.get(k1, 0)}
        for k1, v in views_rows.items()
    ]
    out.sort(key=lambda r: r["v"], reverse=True)
    return out


async def province_bubbles(session: AsyncSession, day: str) -> list[dict]:
    """Bong bóng tỉnh 1 ngày: {province, views, places} ORDER BY views DESC."""
    views = func.sum(AcmProvinceDaily.views).label("views")
    stmt = (
        select(
            AcmProvinceDaily.province_code.label("province"),
            views,
            func.sum(AcmProvinceDaily.places).label("places"),
        )
        .where(AcmProvinceDaily.day == _as_date(day))
        .group_by(AcmProvinceDaily.province_code)
        .order_by(desc(views))
    )
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]


async def meta_provinces(session: AsyncSession, day: str) -> list[dict]:
    """Tỉnh ngày mới nhất: {province_code, region_name, mien, places}."""
    stmt = (
        select(
            AcmProvinceDaily.province_code,
            AcmProvinceDaily.region_name,
            AcmProvinceDaily.mien,
            AcmProvinceDaily.places,
        )
        .where(AcmProvinceDaily.day == _as_date(day))
        .order_by(desc(AcmProvinceDaily.places))
    )
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]


async def meta_categories(session: AsyncSession, day: str) -> list[dict]:
    """Loại địa điểm ngày mới nhất: {business_category, places}.

    '' -> None (nhóm chưa có nhãn — queries.py bỏ khỏi danh sách meta).
    """
    stmt = (
        select(AcmCategoryDaily.business_category, AcmCategoryDaily.places)
        .where(AcmCategoryDaily.day == _as_date(day))
        .order_by(desc(AcmCategoryDaily.places))
    )
    return [
        {"business_category": _empty_to_none(r["business_category"]),
         "places": int(r["places"] or 0)}
        for r in (await session.execute(stmt)).mappings().all()
    ]
