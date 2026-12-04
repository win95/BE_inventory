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
    AcmMienDaily,
    AcmPlacesCategoryMien,
    AcmProvinceDaily,
    AcmTimeseriesDaily,
    AcmTopPartnersWindow,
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
      by=region -> acm_mien_daily (B1: bảng tổng hợp sẵn theo mien;
      trả thêm provinces = số tỉnh có số liệu ở ngày cuối).
    - k1 '' -> None (NULL phía function).
    """
    start_d, end_d = _as_date(start), _as_date(end)
    if by == "region":
        # B1: by=region đọc bảng tổng hợp sẵn acm_mien_daily (đồng bộ từ
        # fn_reach_by_mien) thay vì group acm_province_daily theo mien —
        # cùng số (views cộng theo ngày, places/provinces ở ngày cuối),
        # không còn phụ thuộc giả định mien của từng tỉnh.
        # Lọc tỉnh/miền (nếu có) resolve sang tập mien qua
        # acm_province_daily — mien của một tỉnh là ổn định.
        allowed_miens: list[str] | None = None
        if province is not None or province_codes is not None:
            stmt = select(AcmProvinceDaily.mien).distinct().where(
                AcmProvinceDaily.day == end_d
            )
            if province is not None:
                stmt = stmt.where(AcmProvinceDaily.province_code == province)
            if province_codes is not None:
                stmt = stmt.where(
                    AcmProvinceDaily.province_code.in_(province_codes)
                )
            allowed_miens = [
                r[0] for r in (await session.execute(stmt)).all() if r[0]
            ]
            if not allowed_miens:
                return []
        views_stmt = (
            select(AcmMienDaily.mien.label("k1"), func.sum(AcmMienDaily.views).label("v"))
            .where(AcmMienDaily.day.between(start_d, end_d))
            .group_by(AcmMienDaily.mien)
        )
        places_stmt = (
            select(
                AcmMienDaily.mien.label("k1"),
                func.sum(AcmMienDaily.places).label("places"),
                func.sum(AcmMienDaily.provinces).label("provinces"),
            )
            .where(AcmMienDaily.day == end_d)
            .group_by(AcmMienDaily.mien)
        )
        if allowed_miens is not None:
            views_stmt = views_stmt.where(AcmMienDaily.mien.in_(allowed_miens))
            places_stmt = places_stmt.where(AcmMienDaily.mien.in_(allowed_miens))
        views_rows = {
            _empty_to_none(r["k1"]): int(r["v"] or 0)
            for r in (await session.execute(views_stmt)).mappings().all()
        }
        end_rows = {
            _empty_to_none(r["k1"]): {
                "places": int(r["places"] or 0),
                "provinces": int(r["provinces"] or 0),
            }
            for r in (await session.execute(places_stmt)).mappings().all()
        }
        out = [
            {"k1": k1, "v": v, "places": end_rows.get(k1, {}).get("places", 0),
             "provinces": end_rows.get(k1, {}).get("provinces", 0)}
            for k1, v in views_rows.items()
        ]
        out.sort(key=lambda r: r["v"], reverse=True)
        return out
    if by == "venue_type":
        table, date_col, key_col = (
            AcmCategoryDaily, AcmCategoryDaily.day, AcmCategoryDaily.business_category,
        )
        extra = []
        if business_category is not None:
            extra.append(AcmCategoryDaily.business_category == business_category)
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
    """Tỉnh ngày mới nhất: {province_code, province_name, region_name, mien, places}."""
    stmt = (
        select(
            AcmProvinceDaily.province_code,
            AcmProvinceDaily.province_name,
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


# --- Phần B (2026-12-04): 3 bảng đã sync nhưng /v1 chưa đọc -----------

async def latest_places_category_mien_date(session: AsyncSession) -> str | None:
    """Ngày mới nhất có số liệu trong acm_places_category_mien."""
    value = await session.scalar(select(func.max(AcmPlacesCategoryMien.day)))
    return value.isoformat() if isinstance(value, datetime.date) else (
        str(value) if value is not None else None)


async def places_by_category_mien(session: AsyncSession, day: str) -> list[dict]:
    """Ma trận loại × miền 1 ngày: {business_category, mien, places}.

    '' -> None (NULL phía function) ở cả 2 khóa, như breakdown/meta.
    """
    stmt = (
        select(
            AcmPlacesCategoryMien.business_category,
            AcmPlacesCategoryMien.mien,
            AcmPlacesCategoryMien.places,
        )
        .where(AcmPlacesCategoryMien.day == _as_date(day))
        .order_by(
            AcmPlacesCategoryMien.business_category,
            AcmPlacesCategoryMien.mien,
        )
    )
    return [
        {"business_category": _empty_to_none(r["business_category"]),
         "mien": _empty_to_none(r["mien"]),
         "places": int(r["places"] or 0)}
        for r in (await session.execute(stmt)).mappings().all()
    ]


async def latest_top_partners_asof(
    session: AsyncSession, window_days: int
) -> str | None:
    """as_of mới nhất đã sync của acm_top_partners_window cho 1 cửa sổ."""
    value = await session.scalar(
        select(func.max(AcmTopPartnersWindow.as_of)).where(
            AcmTopPartnersWindow.window_days == window_days
        )
    )
    return value.isoformat() if isinstance(value, datetime.date) else (
        str(value) if value is not None else None)


async def top_partners(
    session: AsyncSession, window_days: int, as_of: str
) -> list[dict]:
    """Top đối tác 1 cửa sổ: xếp theo rank đã sync (không tính lại)."""
    stmt = (
        select(AcmTopPartnersWindow)
        .where(
            AcmTopPartnersWindow.window_days == window_days,
            AcmTopPartnersWindow.as_of == _as_date(as_of),
        )
        .order_by(AcmTopPartnersWindow.rank)
    )
    rows = (await session.execute(stmt)).scalars().all()
    return [
        {
            "rank": int(r.rank),
            "workspace_id": int(r.workspace_id),
            "workspace_name": r.workspace_name,
            "workspace_class": r.workspace_class,
            "business_category": _empty_to_none(r.business_category),
            "views": int(r.views or 0),
            "places": int(r.places or 0),
        }
        for r in rows
    ]


async def latest_province_daily_date(session: AsyncSession) -> str | None:
    """Ngày mới nhất có số liệu trong acm_province_daily."""
    value = await session.scalar(select(func.max(AcmProvinceDaily.day)))
    return value.isoformat() if isinstance(value, datetime.date) else (
        str(value) if value is not None else None)


async def top_provinces_window(
    session: AsyncSession, start: str, end: str, limit: int
) -> list[dict]:
    """Top tỉnh trong 1 CỬA SỔ (B4 theo bảng chuẩn tran 2026-12-04 15:32,
    mục 7): rank tính lại từ TỔNG views cửa sổ, KHÔNG lấy rank ngày lẻ.

    - views = tổng views trong [start, end] (cộng theo ngày).
    - places/partners/top_categories = giá trị ở NGÀY CUỐI cửa sổ
      (quy ước số tồn như breakdown: places không cộng theo ngày;
      partners distinct cũng không cộng — workspace ở nhiều ngày sẽ
      trùng; top_categories là chuỗi nối ' · ' phía function, BE
      không parse — A6).
    - rank 1 = views cửa sổ cao nhất; tỉnh không có dòng views trong
      cửa sổ không vào danh sách.
    """
    start_d, end_d = _as_date(start), _as_date(end)
    views_rows = {
        r["province_code"]: int(r["v"] or 0)
        for r in (
            await session.execute(
                select(
                    AcmProvinceDaily.province_code,
                    func.sum(AcmProvinceDaily.views).label("v"),
                )
                .where(AcmProvinceDaily.day.between(start_d, end_d))
                .group_by(AcmProvinceDaily.province_code)
            )
        ).mappings().all()
    }
    if not views_rows:
        return []
    end_rows = {
        r.province_code: r
        for r in (
            await session.execute(
                select(AcmProvinceDaily).where(AcmProvinceDaily.day == end_d)
            )
        ).scalars().all()
    }
    ranked = sorted(views_rows.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    out = []
    for i, (code, views) in enumerate(ranked):
        end_row = end_rows.get(code)
        out.append({
            "rank": i + 1,
            "province_code": code,
            "province_name": end_row.province_name if end_row else code,
            "region_name": end_row.region_name if end_row else None,
            "mien": _empty_to_none(end_row.mien) if end_row else None,
            "views": views,
            "places": int(end_row.places or 0) if end_row else 0,
            "partners": int(end_row.partners or 0) if end_row else 0,
            "top_categories": end_row.top_categories if end_row else None,
        })
    return out
