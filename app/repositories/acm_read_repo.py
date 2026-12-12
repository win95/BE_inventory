"""Read-only repository — bảng acm_* đã đồng bộ từ ACM (Phase 1.5 rewire)."""

from __future__ import annotations

import datetime

from sqlalchemy import Date, bindparam, desc, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..data_api.vn_tz import VN_TZ
from ..models import (
    AcmCategoryDaily,
    AcmPlacesCategoryMien,
    AcmProvinceDaily,
    AcmTimeseriesDaily,
    AcmTopPartnersWindow,
)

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


async def views_total(
    session: AsyncSession, start: str, end: str,
    province_codes: list[str] | None = None,
) -> int:
    """Tổng views trong [start, end] (cộng theo ngày). Không lọc: tổng"""
    if province_codes is None:
        value = await session.scalar(
            select(func.coalesce(func.sum(AcmTimeseriesDaily.views), 0)).where(
                AcmTimeseriesDaily.period_date.between(_as_date(start), _as_date(end))
            )
        )
    else:
        value = await session.scalar(
            select(func.coalesce(func.sum(AcmProvinceDaily.views), 0)).where(
                AcmProvinceDaily.day.between(_as_date(start), _as_date(end)),
                AcmProvinceDaily.province_code.in_(province_codes),
            )
        )
    return int(value or 0)


async def kpi_window(
    session: AsyncSession, window_days: int, as_of: str
) -> dict | None:
    """Hàng v_kpi_window toàn quốc — None khi chưa sync (repo call)."""
    row = (
        await session.execute(
            text(
                "SELECT views, views_prev, views_change_pct, "
                "avg_views_per_day, views_per_minute, places, places_prev, "
                "partners, partners_prev, provinces, provinces_total "
                "FROM v_kpi_window WHERE scope_type = 'national' "
                "AND window_days = :w AND as_of = :d"
            ),
            {"w": window_days, "d": _as_date(as_of)},
        )
    ).mappings().first()
    return dict(row) if row is not None else None


async def kpi_window_scope(
    session: AsyncSession, window_days: int, as_of: str,
    province_codes: list[str], region: str | None = None,
    province: str | None = None,
) -> dict | None:
    """KPI window phạm vi lọc từ v_kpi_window, None khi thiếu hàng (repo call)."""
    if not province_codes:
        return None
    params = {"w": window_days, "d": _as_date(as_of)}
    if region is not None and province is None:
        scope_type, params["key"] = "region", region
    elif len(set(province_codes)) == 1:
        scope_type, params["key"] = "province", province_codes[0]
    else:
        scope_type = None
    if scope_type is not None:
        # Hàng region/province trong view đã cộng sẵn phạm vi (repo call).
        row = (
            await session.execute(
                text(
                    "SELECT views, views_prev, places, places_prev, n_provinces "
                    "FROM v_kpi_window WHERE scope_type = :scope "
                    "AND scope_key = :key AND window_days = :w AND as_of = :d"
                ),
                {**params, "scope": scope_type},
            )
        ).mappings().first()
        # Thiếu hàng tỉnh nào thì n_provinces hụt so với tập mã kỳ vọng (repo call).
        if row is None or int(row["n_provinces"]) != len(set(province_codes)):
            return None
    else:
        # Tập mã tuỳ ý: cộng hàng tỉnh trong view, vẫn kiểm đủ hàng (repo call).
        stmt = text(
            "SELECT COUNT(*) AS n_provinces, "
            "COALESCE(SUM(views), 0) AS views, "
            "COALESCE(SUM(views_prev), 0) AS views_prev, "
            "COALESCE(SUM(places), 0) AS places, "
            "COALESCE(SUM(places_prev), 0) AS places_prev "
            "FROM v_kpi_window WHERE scope_type = 'province' "
            "AND scope_key IN :codes AND window_days = :w AND as_of = :d"
        ).bindparams(bindparam("codes", expanding=True))
        params["codes"] = list(set(province_codes))
        row = (await session.execute(stmt, params)).mappings().one()
        if int(row["n_provinces"]) != len(set(province_codes)):
            return None
    return {
        "views": int(row["views"] or 0),
        "views_prev": int(row["views_prev"] or 0),
        "places": int(row["places"] or 0),
        "places_prev": int(row["places_prev"] or 0),
    }


async def places_on(
    session: AsyncSession, day: str,
    province_codes: list[str] | None = None,
) -> int:
    """Tổng places cuối ngày (cộng theo tỉnh — mỗi địa điểm thuộc 1 tỉnh)."""
    stmt = select(func.coalesce(func.sum(AcmProvinceDaily.places), 0)).where(
        AcmProvinceDaily.day == _as_date(day)
    )
    if province_codes is not None:
        stmt = stmt.where(AcmProvinceDaily.province_code.in_(province_codes))
    value = await session.scalar(stmt)
    return int(value or 0)


async def provinces_covered_on(
    session: AsyncSession, day: str,
    province_codes: list[str] | None = None,
) -> int:
    """Số tỉnh có số liệu trong ngày (views > 0 hoặc places > 0)."""
    stmt = select(func.count()).where(
        AcmProvinceDaily.day == _as_date(day),
        (AcmProvinceDaily.views > 0) | (AcmProvinceDaily.places > 0),
    )
    if province_codes is not None:
        stmt = stmt.where(AcmProvinceDaily.province_code.in_(province_codes))
    value = await session.scalar(stmt)
    return int(value or 0)


def _bucket_expr(granularity: str, date_col):
    """Bucket thời gian — cùng 3 literal với facts_repo._bucket_expr"""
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
    """(period, v) views cho 1 cửa sổ — caller chạy 2 lần (kỳ này + kỳ trước)."""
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
    """Dòng breakdown {k1, v, places} — ORDER BY v DESC."""
    start_d, end_d = _as_date(start), _as_date(end)
    if by == "region":
        # B1: v_reach_by_region, views cộng cửa sổ, places/provinces ngày cuối (repo call).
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
        sql = (
            "SELECT mien AS k1, SUM(views) AS v, "
            "COALESCE(SUM(places) FILTER (WHERE day = :end), 0) AS places, "
            "COALESCE(SUM(provinces) FILTER (WHERE day = :end), 0) AS provinces "
            "FROM v_reach_by_region WHERE day BETWEEN :start AND :end "
        )
        params = {"start": start_d, "end": end_d}
        if allowed_miens is not None:
            sql += "AND mien IN :miens "
            params["miens"] = allowed_miens
        stmt = text(sql + "GROUP BY mien ORDER BY v DESC")
        if allowed_miens is not None:
            stmt = stmt.bindparams(bindparam("miens", expanding=True))
        return [
            {"k1": r["k1"], "v": int(r["v"] or 0),
             "places": int(r["places"] or 0),
             "provinces": int(r["provinces"] or 0)}
            for r in (await session.execute(stmt, params)).mappings().all()
        ]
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


async def province_codes_by_region_names(
    session: AsyncSession, region_names: list[str],
) -> list[str]:
    """Mã tỉnh có region_name thuộc danh sách (từ acm_province_daily —"""
    if not region_names:
        return []
    stmt = (
        select(AcmProvinceDaily.province_code)
        .where(AcmProvinceDaily.region_name.in_(region_names))
        .distinct()
        .order_by(AcmProvinceDaily.province_code)
    )
    return [r for (r,) in (await session.execute(stmt)).all()]


async def province_code_exists(session: AsyncSession, code: str) -> bool:
    """Mã tỉnh có trong dữ liệu ACM không (acm_province_daily)."""
    return (
        (await session.execute(
            select(AcmProvinceDaily.province_code)
            .where(AcmProvinceDaily.province_code == code)
            .limit(1)
        )).first()
        is not None
    )


async def list_province_code_names(session: AsyncSession) -> list[dict]:
    """Cặp (province_code, province_name) phân biệt trong"""
    stmt = (
        select(
            AcmProvinceDaily.province_code,
            AcmProvinceDaily.province_name,
        )
        .distinct()
        .order_by(AcmProvinceDaily.province_code)
    )
    return [
        {"province_code": code, "province_name": name}
        for code, name in (await session.execute(stmt)).all()
    ]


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
    """Loại địa điểm ngày mới nhất: {business_category, places}."""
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



async def latest_places_category_mien_date(session: AsyncSession) -> str | None:
    """Ngày mới nhất có số liệu trong acm_places_category_mien."""
    value = await session.scalar(select(func.max(AcmPlacesCategoryMien.day)))
    return value.isoformat() if isinstance(value, datetime.date) else (
        str(value) if value is not None else None)


async def places_by_category_mien(
    session: AsyncSession, day: str, mien: str | None = None,
) -> list[dict]:
    """Ma trận loại × miền 1 ngày: {business_category, mien, places}."""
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
    if mien is not None:
        stmt = stmt.where(AcmPlacesCategoryMien.mien == mien)
    return [
        {"business_category": _empty_to_none(r["business_category"]),
         "mien": _empty_to_none(r["mien"]),
         "places": int(r["places"] or 0)}
        for r in (await session.execute(stmt)).mappings().all()
    ]


async def latest_top_partners_asof(
    session: AsyncSession, window_days: int,
    province_codes: list[str] | None = None,
) -> str | None:
    """as_of mới nhất đã sync của acm_top_partners_window cho 1 cửa sổ."""
    stmt = select(func.max(AcmTopPartnersWindow.as_of)).where(
        AcmTopPartnersWindow.window_days == window_days
    )
    if province_codes is None:
        stmt = stmt.where(AcmTopPartnersWindow.province_code == "")
    else:
        stmt = stmt.where(
            AcmTopPartnersWindow.province_code.in_(province_codes)
        )
    value = await session.scalar(stmt)
    return value.isoformat() if isinstance(value, datetime.date) else (
        str(value) if value is not None else None)


async def latest_province_partners_asof(
    session: AsyncSession, window_days: int,
) -> str | None:
    """as_of mới nhất có hàng theo tỉnh (province_code != '') của 1 cửa"""
    value = await session.scalar(
        select(func.max(AcmTopPartnersWindow.as_of)).where(
            AcmTopPartnersWindow.window_days == window_days,
            AcmTopPartnersWindow.province_code != "",
        )
    )
    return value.isoformat() if isinstance(value, datetime.date) else (
        str(value) if value is not None else None)


async def top_partners(
    session: AsyncSession, window_days: int, as_of: str,
    province_codes: list[str] | None = None,
) -> list[dict]:
    """Top đối tác 1 cửa sổ."""
    if province_codes is None:
        stmt = (
            select(AcmTopPartnersWindow)
            .where(
                AcmTopPartnersWindow.window_days == window_days,
                AcmTopPartnersWindow.as_of == _as_date(as_of),
                AcmTopPartnersWindow.province_code == "",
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
    stmt = (
        select(
            AcmTopPartnersWindow.workspace_id,
            func.max(AcmTopPartnersWindow.workspace_name).label("workspace_name"),
            func.max(AcmTopPartnersWindow.workspace_class).label("workspace_class"),
            func.max(AcmTopPartnersWindow.business_category).label("business_category"),
            func.sum(AcmTopPartnersWindow.views).label("views"),
            func.sum(AcmTopPartnersWindow.places).label("places"),
        )
        .where(
            AcmTopPartnersWindow.window_days == window_days,
            AcmTopPartnersWindow.as_of == _as_date(as_of),
            AcmTopPartnersWindow.province_code.in_(province_codes),
        )
        .group_by(AcmTopPartnersWindow.workspace_id)
        .order_by(desc(func.sum(AcmTopPartnersWindow.views)))
        .limit(10)
    )
    rows = (await session.execute(stmt)).mappings().all()
    return [
        {
            "rank": i,
            "workspace_id": int(r["workspace_id"]),
            "workspace_name": r["workspace_name"],
            "workspace_class": r["workspace_class"],
            "business_category": _empty_to_none(r["business_category"]),
            "views": int(r["views"] or 0),
            "places": int(r["places"] or 0),
        }
        for i, r in enumerate(rows, start=1)
    ]


async def count_partners_in_scope(
    session: AsyncSession, window_days: int, as_of: str,
    province_codes: list[str],
) -> int:
    """Số workspace distinct trong phạm vi (tỉnh) từ hàng top-partners"""
    value = await session.scalar(
        select(func.count(func.distinct(AcmTopPartnersWindow.workspace_id))).where(
            AcmTopPartnersWindow.window_days == window_days,
            AcmTopPartnersWindow.as_of == _as_date(as_of),
            AcmTopPartnersWindow.province_code.in_(province_codes),
        )
    )
    return int(value or 0)


async def latest_province_daily_date(session: AsyncSession) -> str | None:
    """Ngày mới nhất có số liệu trong acm_province_daily."""
    value = await session.scalar(select(func.max(AcmProvinceDaily.day)))
    return value.isoformat() if isinstance(value, datetime.date) else (
        str(value) if value is not None else None)


async def top_provinces_window(
    session: AsyncSession, start: str, end: str, limit: int,
    province_codes: list[str] | None = None,
) -> list[dict]:
    """Top tỉnh trong 1 cửa sổ từ v_province_ranking (repo call)."""
    if province_codes is not None and not province_codes:
        return []
    sql = (
        "SELECT province_code, SUM(views) AS views, "
        "MAX(province_name) FILTER (WHERE day = :end) AS province_name, "
        "MAX(region_name) FILTER (WHERE day = :end) AS region_name, "
        "MAX(mien) FILTER (WHERE day = :end) AS mien, "
        "COALESCE(MAX(places) FILTER (WHERE day = :end), 0) AS places, "
        "COALESCE(MAX(partners) FILTER (WHERE day = :end), 0) AS partners, "
        "MAX(top_categories) FILTER (WHERE day = :end) AS top_categories "
        "FROM v_province_ranking WHERE day BETWEEN :start AND :end "
    )
    params = {"start": _as_date(start), "end": _as_date(end), "limit": limit}
    if province_codes is not None:
        sql += "AND province_code IN :codes "
        params["codes"] = province_codes
    stmt = text(
        sql + "GROUP BY province_code "
        "ORDER BY views DESC, province_code LIMIT :limit"
    )
    if province_codes is not None:
        stmt = stmt.bindparams(bindparam("codes", expanding=True))
    rows = (await session.execute(stmt, params)).mappings().all()
    return [
        {
            "rank": i + 1,
            "province_code": r["province_code"],
            "province_name": r["province_name"] or r["province_code"],
            "region_name": r["region_name"],
            "mien": r["mien"],
            "views": int(r["views"] or 0),
            "places": int(r["places"] or 0),
            "partners": int(r["partners"] or 0),
            "top_categories": r["top_categories"],
        }
        for i, r in enumerate(rows)
    ]


async def top_provinces_kpi_window(
    session: AsyncSession, window_days: int, as_of: str, limit: int,
    province_codes: list[str] | None = None,
) -> list[dict] | None:
    """Xếp hạng tỉnh từ hàng tỉnh v_kpi_window, None khi thiếu hàng (repo call)."""
    if province_codes is not None and not province_codes:
        return []
    params = {"w": window_days, "end": _as_date(as_of)}
    sql = (
        "SELECT k.scope_key AS province_code, k.views, k.places, k.partners, "
        "d.province_name, d.region_name, d.mien, d.top_categories "
        "FROM v_kpi_window k "
        "LEFT JOIN v_province_ranking d "
        "ON d.province_code = k.scope_key AND d.day = :end "
        "WHERE k.scope_type = 'province' AND k.window_days = :w "
        "AND k.as_of = :end "
    )
    if province_codes is not None:
        sql += "AND k.scope_key IN :codes "
        params["codes"] = list(set(province_codes))
    stmt = text(sql + "ORDER BY k.views DESC, k.scope_key")
    if province_codes is not None:
        stmt = stmt.bindparams(bindparam("codes", expanding=True))
    rows = (await session.execute(stmt, params)).mappings().all()
    # Đủ hàng mới dùng: thiếu tỉnh nào (sync chưa chạy/hỏng dở) thì
    # trả None để caller fallback daily, không xếp hạng thiếu lặng lẽ.
    if province_codes is not None:
        expected = set(province_codes)
    else:
        expected = {
            r[0]
            for r in await session.execute(
                text(
                    "SELECT DISTINCT province_code FROM v_province_ranking "
                    "WHERE day = :end"
                ),
                {"end": _as_date(as_of)},
            )
        }
    if not expected.issubset({r["province_code"] for r in rows}):
        return None
    return [
        {
            "rank": i + 1,
            "province_code": r["province_code"],
            "province_name": r["province_name"] or r["province_code"],
            "region_name": r["region_name"],
            "mien": r["mien"],
            "views": int(r["views"] or 0),
            "places": int(r["places"] or 0),
            "partners": int(r["partners"] or 0),
            "top_categories": r["top_categories"],
        }
        for i, r in enumerate(rows[:limit])
    ]
