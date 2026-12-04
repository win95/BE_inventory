"""Tầng gọi function ACM — input/output có model tường minh (D-1.5-02).

ACM (ACMBASE_URL) KHÔNG có bảng dữ liệu, chỉ có function (schema
``reporting``) — định nghĩa trong ``Function_define_data_network_acm.sql``
(commit 84d3671). Mỗi function ACM có 1 Params model (input) + 1 Row model
(output), đều là Pydantic ``BaseModel``. Row model có ``extra="forbid"``:
sai tên cột / thừa cột / thiếu cột là lỗi ngay tại biên, không lọt dict
sai xuống service/router.

Đây là ngoại lệ có chủ ý với quy ước dict của ``_common.py`` (D-1): dict
không bắt được lỗi tên cột khi contract nằm ở DB khác (phía ACM), mà 7
function này có ~40 cột. Input model cũng bắt kiểu tham số: ngày phải là
``date`` thật (bind chuỗi thành varchar làm sai so sánh ngày — xem cảnh
báo trong ``queries.py``), ``grain`` chỉ nhận day/week/month.

Gọi function bắt buộc ``sqlalchemy.text("SELECT * FROM fn_x(:p)")`` +
bind params (D-1.5-01): ngoại lệ duy nhất cho quy tắc "không raw SQL"
của spec refactor, chỉ trong file này, tham số LUÔN bind, không nối
chuỗi vào SQL.

Hai bẫy DEFAULT (bind NULL không kích hoạt DEFAULT của Postgres):
- ``fn_places_by_category_mien(p_to DEFAULT CURRENT_DATE)``: bind NULL
  sẽ truyền NULL thật (``created_date <= NULL`` → 0 dòng), nên SQL dùng
  ``COALESCE(:p_to, CURRENT_DATE)``.
- ``fn_top_partners(p_limit DEFAULT 10)``: tương tự, SQL dùng
  ``COALESCE(:p_limit, 10)``.
- Các param ``DEFAULT NULL`` khác thì bind NULL là đúng (NULL = không lọc).

Tầng này CHỈ gọi function qua session ACM (``db.connect_acm()``) và
không bao giờ write. Việc rewire ``queries.py`` sang tầng này chờ quyết
contract C1 + fallback Q1 (xem ``acm-functions-can-hoi.md`` §8–§9).
"""

from __future__ import annotations

import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


class _StrictModel(BaseModel):
    """Base cho Params + Row: thừa field là lỗi (bắt typo ngay)."""

    model_config = ConfigDict(extra="forbid")


# --- fn_network_kpi --------------------------------------------------------
# Thẻ KPI trang Mạng lưới: 1 dòng. views_change_pct NULL khi kỳ trước = 0.


class FnNetworkKpiParams(_StrictModel):
    from_date: datetime.date
    to_date: datetime.date
    province_code: str | None = None
    business_category: str | None = None
    is_network: bool | None = None


class FnNetworkKpiRow(_StrictModel):
    views: int
    views_prev: int
    views_change_pct: float | None
    avg_views_per_day: float
    views_per_minute: float
    places: int
    places_prev: int
    partners: int
    partners_prev: int
    provinces: int
    provinces_total: int


async def network_kpi(
    session: AsyncSession, params: FnNetworkKpiParams
) -> FnNetworkKpiRow | None:
    """SELECT 1 dòng KPI. Trả None khi function không trả dòng nào."""
    rows = (
        await session.execute(
            text(
                "SELECT * FROM reporting.fn_network_kpi"
                "(:p_from, :p_to, :p_province_code, :p_business_category, :p_is_network)"
            ),
            {
                "p_from": params.from_date,
                "p_to": params.to_date,
                "p_province_code": params.province_code,
                "p_business_category": params.business_category,
                "p_is_network": params.is_network,
            },
        )
    ).mappings().all()
    if not rows:
        return None
    return FnNetworkKpiRow.model_validate(dict(rows[0]))


# --- fn_places_by_category_mien --------------------------------------------
# Số địa điểm (kể cả không chạy QC, đã tạo tới p_to) theo loại × miền.
# business_category NULL = chưa có nhãn; mien NULL = chưa xác định tỉnh.


class FnPlacesByCategoryMienParams(_StrictModel):
    to_date: datetime.date | None = None  # None -> CURRENT_DATE (COALESCE)


class FnPlacesByCategoryMienRow(_StrictModel):
    business_category: str | None
    mien: str | None
    places: int


async def places_by_category_mien(
    session: AsyncSession, params: FnPlacesByCategoryMienParams
) -> list[FnPlacesByCategoryMienRow]:
    rows = (
        await session.execute(
            text(
                "SELECT * FROM reporting.fn_places_by_category_mien"
                "(COALESCE(:p_to, CURRENT_DATE))"
            ),
            {"p_to": params.to_date},
        )
    ).mappings().all()
    return [FnPlacesByCategoryMienRow.model_validate(dict(r)) for r in rows]


# --- fn_reach_by_category --------------------------------------------------


class FnReachByCategoryParams(_StrictModel):
    from_date: datetime.date
    to_date: datetime.date
    province_code: str | None = None
    is_network: bool | None = None


class FnReachByCategoryRow(_StrictModel):
    business_category: str | None
    places: int
    partners: int
    views: int
    avg_views_per_day: float
    views_share_pct: float | None


async def reach_by_category(
    session: AsyncSession, params: FnReachByCategoryParams
) -> list[FnReachByCategoryRow]:
    rows = (
        await session.execute(
            text(
                "SELECT * FROM reporting.fn_reach_by_category"
                "(:p_from, :p_to, :p_province_code, :p_is_network)"
            ),
            {
                "p_from": params.from_date,
                "p_to": params.to_date,
                "p_province_code": params.province_code,
                "p_is_network": params.is_network,
            },
        )
    ).mappings().all()
    return [FnReachByCategoryRow.model_validate(dict(r)) for r in rows]


# --- fn_reach_by_mien ------------------------------------------------------


class FnReachByMienParams(_StrictModel):
    from_date: datetime.date
    to_date: datetime.date
    business_category: str | None = None
    is_network: bool | None = None


class FnReachByMienRow(_StrictModel):
    mien: str | None
    views: int
    avg_views_per_day: float
    places: int
    provinces: int


async def reach_by_mien(
    session: AsyncSession, params: FnReachByMienParams
) -> list[FnReachByMienRow]:
    rows = (
        await session.execute(
            text(
                "SELECT * FROM reporting.fn_reach_by_mien"
                "(:p_from, :p_to, :p_business_category, :p_is_network)"
            ),
            {
                "p_from": params.from_date,
                "p_to": params.to_date,
                "p_business_category": params.business_category,
                "p_is_network": params.is_network,
            },
        )
    ).mappings().all()
    return [FnReachByMienRow.model_validate(dict(r)) for r in rows]


# --- fn_reach_by_province --------------------------------------------------
# Đủ 34 tỉnh v2, tỉnh không có số liệu = 0. top_categories NULL khi tỉnh
# không có loại địa điểm nào có số liệu.


class FnReachByProvinceParams(_StrictModel):
    from_date: datetime.date
    to_date: datetime.date
    business_category: str | None = None
    is_network: bool | None = None


class FnReachByProvinceRow(_StrictModel):
    rank: int
    province_code: str
    province_name: str
    region_name: str | None
    mien: str | None
    views: int
    avg_views_per_day: float
    places: int
    partners: int
    top_categories: str | None


async def reach_by_province(
    session: AsyncSession, params: FnReachByProvinceParams
) -> list[FnReachByProvinceRow]:
    rows = (
        await session.execute(
            text(
                "SELECT * FROM reporting.fn_reach_by_province"
                "(:p_from, :p_to, :p_business_category, :p_is_network)"
            ),
            {
                "p_from": params.from_date,
                "p_to": params.to_date,
                "p_business_category": params.business_category,
                "p_is_network": params.is_network,
            },
        )
    ).mappings().all()
    return [FnReachByProvinceRow.model_validate(dict(r)) for r in rows]


# --- fn_reach_timeseries ---------------------------------------------------
# Lượt tiếp cận theo ngày/tuần/tháng, đủ mọi kỳ trong [from, to], kỳ không
# có số liệu = 0. Tuần bắt đầu thứ Hai.


class FnReachTimeseriesParams(_StrictModel):
    grain: Literal["day", "week", "month"]
    from_date: datetime.date
    to_date: datetime.date
    province_code: str | None = None
    business_category: str | None = None
    is_network: bool | None = None


class FnReachTimeseriesRow(_StrictModel):
    period_start: datetime.date
    period_end: datetime.date
    days: int
    views: int
    avg_views_per_day: float


async def reach_timeseries(
    session: AsyncSession, params: FnReachTimeseriesParams
) -> list[FnReachTimeseriesRow]:
    rows = (
        await session.execute(
            text(
                "SELECT * FROM reporting.fn_reach_timeseries"
                "(:p_grain, :p_from, :p_to, :p_province_code, "
                ":p_business_category, :p_is_network)"
            ),
            {
                "p_grain": params.grain,
                "p_from": params.from_date,
                "p_to": params.to_date,
                "p_province_code": params.province_code,
                "p_business_category": params.business_category,
                "p_is_network": params.is_network,
            },
        )
    ).mappings().all()
    return [FnReachTimeseriesRow.model_validate(dict(r)) for r in rows]


# --- fn_top_partners -------------------------------------------------------
# Top p_limit workspace theo lượt tiếp cận. Đồng hạng có thể trả nhiều
# hơn p_limit dòng. workspace_name/class NULL khi workspace không có
# trong dim_workspace (LEFT JOIN).


class FnTopPartnersParams(_StrictModel):
    from_date: datetime.date
    to_date: datetime.date
    limit: int | None = None  # None -> 10 (COALESCE)
    province_code: str | None = None
    business_category: str | None = None
    is_network: bool | None = None


class FnTopPartnersRow(_StrictModel):
    rank: int
    workspace_id: int
    workspace_name: str | None
    workspace_class: str | None
    business_category: str | None
    views: int
    places: int


async def top_partners(
    session: AsyncSession, params: FnTopPartnersParams
) -> list[FnTopPartnersRow]:
    rows = (
        await session.execute(
            text(
                "SELECT * FROM reporting.fn_top_partners"
                "(:p_from, :p_to, COALESCE(:p_limit, 10), :p_province_code, "
                ":p_business_category, :p_is_network)"
            ),
            {
                "p_from": params.from_date,
                "p_to": params.to_date,
                "p_limit": params.limit,
                "p_province_code": params.province_code,
                "p_business_category": params.business_category,
                "p_is_network": params.is_network,
            },
        )
    ).mappings().all()
    return [FnTopPartnersRow.model_validate(dict(r)) for r in rows]
