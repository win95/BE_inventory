"""Tầng truy vấn dữ liệu cho /v1/* (BE 31-35) — REWIRE Phase 1.5 sang bảng acm_*.

Nguồn số liệu: bảng acm_* trong DATABASE_URL (đồng bộ từ ACM, xem
app/repositories/acm_read_repo.py). Đường đọc cũ (fact_daily_metrics /
agg_national_daily / fact_hex qua facts_repo) KHÔNG còn được gọi ở đây —
facts_repo/dims_repo giữ lại làm code cũ, quyết xóa sau.

- Mọi hàm nhận `identity` đã xác thực; kiểm tra quyền ĐÃ XONG ở router
  (permissions/data.py: check_*) TRƯỚC KHI gọi vào đây — hàm query chỉ áp giới hạn tầng
  (clamp cửa sổ, lọc region) chứ không tự quyết quyền.
- Không endpoint nào trả tọa độ thô hay doanh thu.
- Identity/normalize/labels giữ app DB như cũ (resolve_identity,
  normalize_*, labels_repo, dims_repo.list_provinces/list_industries/
  list_ad_formats). Lọc region trên ACM resolve qua region_mappings
  (DATA) + acm_province_daily.region_name — KHÔNG dùng
  dims_repo.provinces_in_region/province_region (tra theo tên tỉnh,
  sai từ vựng với mã tỉnh ACM).

CONTRACT views-centric (C1 chưa có đáp án tran — quyết định rewire, xem
báo cáo Phase 1.5): 7 function ACM chỉ trả views/places/partners nên
- snapshot: views + places + partners (distinct, chỉ có cho cửa sổ
  30/90/365 đã sync) + provinces_covered; connections/venues KHÔNG còn
  trả (không có nguồn — không bịa số).
- timeseries/breakdown với metric connections/venues/partners/
  connections_per_venue (kể cả metric MẶC ĐỊNH connections): trả rỗng +
  note, KHÔNG 400 (tên metric vẫn hợp lệ — 400 INVALID_METRIC chỉ cho
  tên không tồn tại, đã chặn ở params.normalize_metric).
- breakdown rows: value/views/places thay cho value/connections/venues;
  ngưỡng gộp "Khác" áp theo cặp tương đương (places >= 5 VÀ views >= 1000).
- hexes: bong bóng tỉnh phục vụ được (views/places theo ngày); ô H3
  res 7/8 trả rỗng + note (không có nguồn).
- split_by (chiều thứ 2) và lọc joint tỉnh/miền×loại: trả rỗng + note
  (bảng sync không có joint theo views).
- by=venue_type <- business_category (C3 chưa chốt: map thẳng, giá trị
  ACM có thể khác venue_types.csv); by=region <- mien (C4 chưa chốt:
  group acm_province_daily theo mien).
"""

import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import NoDataError, invalid_param
from ..dependencies.auth import Identity
from ..models import CulturePoint, Province
from ..permissions import policy
from ..repositories import acm_read_repo, dims_repo
from ..repositories import labels as labels_repo
from ..repositories import provinces as provinces_repo
from ..repositories import region_mappings as region_mappings_repo
from ..utils.fold import norm
from . import hexes as hexes_lib

# Re-export để router bắt queries.NoDataError như cũ (class gốc ở core).
__all__ = ["NoDataError"]

# Metric đã biết tên nhưng KHÔNG có nguồn views từ bảng sync (xem docstring
# module): endpoint trả rỗng + note thay vì 400.
_NO_SOURCE_METRICS = frozenset(
    {"connections", "venues", "partners", "connections_per_venue"}
)
_NO_SOURCE_NOTE = (
    "Chỉ số '{metric}' chưa có nguồn từ ACM: 7 function ACM chỉ trả views "
    "(lượt xem), places (địa điểm) và partners theo cửa sổ — dùng metric=views."
)
_NO_JOINT_NOTE = (
    "Lọc đồng thời tỉnh/miền + loại địa điểm chưa có nguồn: bảng sync không "
    "có joint tỉnh×loại theo views (acm_places_category_mien chỉ có places)."
)
_NO_SPLIT_NOTE = (
    "Chưa hỗ trợ split_by '{split_by}': bảng sync không có joint 2 chiều theo views."
)
_NO_H3_NOTE = (
    "Ô H3 res {res} chưa có nguồn từ ACM: 7 function ACM không trả dữ liệu H3."
)
_UNLABELLED = "Chưa có nhãn"


async def _latest_date(session: AsyncSession) -> str | None:
    return await acm_read_repo.latest_date(session)


async def asof(session: AsyncSession) -> dict:
    return await acm_read_repo.asof_payload(session)


async def _require_data(session: AsyncSession) -> str:
    latest = await _latest_date(session)
    if latest is None:
        raise NoDataError("Chưa có dữ liệu tổng hợp trong DB.")
    return latest


def _parse_date(value: str | None) -> datetime.date | None:
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def _period_key(period) -> str:
    """period repo trả kiểu native (date/str) -> chuỗi như PgRow cũ."""
    if isinstance(period, datetime.date):
        return period.isoformat()
    return str(period)


def clamp_window(
    identity: Identity, latest: str, from_s: str | None, to_s: str | None,
    default_days: int,
) -> tuple[str, str, bool]:
    """Cắt cửa sổ về giới hạn tầng (khung §0.2: clamp ở server, ghi log).

    Trả (from_date, to_date, clamped). Neo theo ngày dữ liệu mới nhất
    (không phải ngày wall-clock) để ETL chạy tay vẫn nhất quán.
    """
    latest_d = datetime.date.fromisoformat(latest)
    max_days = policy.max_days(identity.tier)
    to_d = _parse_date(to_s) or latest_d
    from_d = _parse_date(from_s)
    to_d = min(to_d, latest_d)
    if from_d is None:
        from_d = to_d - datetime.timedelta(days=default_days - 1)
    from_d = min(from_d, to_d)
    clamped = False
    if (to_d - from_d).days + 1 > max_days:
        from_d = to_d - datetime.timedelta(days=max_days - 1)
        clamped = True
    # Không chỉ giới hạn ĐỘ DÀI cửa sổ mà cả ĐỘ MỚI: tầng chỉ đọc được
    # max_days ngày gần nhất tính từ ngày dữ liệu mới nhất (Khách không
    # được đọc một cửa sổ 30 ngày bất kỳ trong quá khứ).
    min_d = latest_d - datetime.timedelta(days=max_days - 1)
    if from_d < min_d:
        from_d = min_d
        clamped = True
    if to_d < min_d:
        to_d = min_d
        clamped = True
    return from_d.isoformat(), to_d.isoformat(), clamped


def clamp_date(identity: Identity, latest: str, date_s: str | None) -> str:
    """Một ngày (hexes ?date=) kẹp vào cửa sổ tầng [latest - max_days + 1, latest].

    date_s sai định dạng -> AppError 400 INVALID_PARAM (router trả 400).
    """
    latest_d = datetime.date.fromisoformat(latest)
    if not date_s:
        return latest
    d = _parse_date(date_s)
    if d is None:
        raise invalid_param("date phải dạng YYYY-MM-DD.")
    min_d = latest_d - datetime.timedelta(days=policy.max_days(identity.tier) - 1)
    return min(max(d, min_d), latest_d).isoformat()


async def _region_province_codes(
    session: AsyncSession, region: str | None
) -> list[str] | None:
    """region (Bac/Trung/Nam) -> mã tỉnh ACM (province_code).

    Resolve qua BẢNG MAPPING region_mappings (DATA, seed từ
    scripts/data/region_mappings.csv) rồi tra mã tỉnh theo
    region_name trong acm_province_daily:
      region -> [tên miền địa lý] -> [mã tỉnh].
    ĐÃ SỬA 2026-12-08: bản cũ dùng dims_repo.provinces_in_region =
    select(Province.province).where(Province.region == region) —
    Province.region đã đúng là Bac/Trung/Nam (provinces.csv: 15/8/11),
    nhưng hàm trả TÊN tỉnh ("Ha Noi") trong khi mọi truy vấn ACM lọc
    theo province_code ("100001") nên không khớp gì và lọc region
    luôn rỗng.
    None = không lọc; [] = lọc không khớp tỉnh nào (fail-closed).
    """
    if region is None:
        return None
    names = await region_mappings_repo.names_for_region(session, region)
    if not names:
        return []
    return await acm_read_repo.province_codes_by_region_names(session, names)


async def _filter_codes(
    session: AsyncSession, region: str | None, province: str | None,
) -> list[str] | None:
    """Tập mã tỉnh hiệu lực cho filter region/province (snapshot, B4).

    - không lọc -> None (toàn quốc, đi đường nhanh cũ).
    - chỉ region -> mã tỉnh của miền đó.
    - chỉ province -> [mã tỉnh đó] (province đã normalize ra mã).
    - cả hai -> giao: [province] nếu tỉnh thuộc miền, [] nếu không.
    """
    if region is None and province is None:
        return None
    codes = await _region_province_codes(session, region)
    if province is None:
        return codes
    if codes is None:
        return [province]
    return [province] if province in codes else []


async def _mien_label(session: AsyncSession, region: str) -> str | None:
    """Nhãn mien của 1 miền theo data_labels (vd Bac -> "Miền Bắc").
    None khi chưa seed nhãn — caller phải xử lý, không đoán nhãn."""
    return await labels_repo.get_label_or_none(session, "region", region)


async def snapshot(
    session: AsyncSession, identity: Identity, days: int,
    include_views: bool = True,
    region: str | None = None, province: str | None = None,
) -> dict:
    """Tổng toàn quốc trong cửa sổ + tăng trưởng so với kỳ trước (BE 32).

    Nguồn ACM: views cộng theo ngày; places = tổng places cuối cửa sổ;
    partners = distinct toàn cửa sổ, CHỈ CÓ khi dòng acm_kpi_window của
    đúng (days, ngày mới nhất) đã sync (cửa sổ 30/90/365) — các cửa sổ
    khác partners = null + note (không cộng partners từ bảng daily vì
    workspace ở nhiều tỉnh sẽ bị đếm trùng).
    growth_pct/per_day/per_minute tính trên views (không còn connections).
    `include_views=False` không còn xảy ra với views (views mở cho cả 3
    tầng từ quyết định 2026-12-07) — tham số giữ lại cho tương thích.
    Bảng chuẩn tran 2026-12-04 15:32 (mục 1–5): views + growth_pct (1),
    per_day + per_minute (2), places + places_prev (3), partners +
    partners_prev (4), provinces_covered + provinces_total (5).
    places_prev/partners_prev/provinces_total lấy từ dòng KPI khi có;
    đường daily: places_prev = places cuối kỳ trước, partners_prev =
    null (không có nguồn), provinces_total = số tỉnh chuẩn app DB (34).

    region/province (đã normalize — region Bac/Trung/Nam, province là
    mã tỉnh): thu hẹp views/places/provinces_covered theo tập tỉnh đó
    (tính từ acm_province_daily). partners cũng thu hẹp: đếm distinct
    workspace từ hàng top-partners theo tỉnh đã sync (chỉ có cho cửa
    sổ 30/90/365; các cửa sổ khác partners = null + note). partners_prev
    chưa có nguồn theo tỉnh nên khi lọc luôn null + note (không bịa số).
    Đường nhanh kpi_window cũng là toàn quốc nên khi lọc luôn đi đường daily.
    """
    latest = await _require_data(session)
    max_days = policy.max_days(identity.tier)
    clamped = False
    if days > max_days:
        days = max_days
        clamped = True
    days = max(days, 1)
    end = datetime.date.fromisoformat(latest)
    start = end - datetime.timedelta(days=days - 1)
    prev_end = start - datetime.timedelta(days=1)
    prev_start = prev_end - datetime.timedelta(days=days - 1)

    codes = await _filter_codes(session, region, province)
    kpi = None
    partners_note: str | None = None
    if codes is None:
        kpi = await acm_read_repo.kpi_window(session, days, end.isoformat())
    if kpi is not None:
        cur_views = int(kpi["views"] or 0)
        places = int(kpi["places"] or 0)
        places_prev = int(kpi["places_prev"] or 0)
        partners = int(kpi["partners"] or 0)
        partners_prev = int(kpi["partners_prev"] or 0)
        provinces_total = int(kpi["provinces_total"] or 0)
        growth = kpi["views_change_pct"]
        if growth is not None:
            growth = round(float(growth), 2)
        per_day = round(float(kpi["avg_views_per_day"] or 0), 2)
        per_minute = round(float(kpi["views_per_minute"] or 0), 2)
    else:
        cur_views = await acm_read_repo.views_total(
            session, start.isoformat(), end.isoformat(),
            province_codes=codes,
        )
        prev_views = await acm_read_repo.views_total(
            session, prev_start.isoformat(), prev_end.isoformat(),
            province_codes=codes,
        )
        places = await acm_read_repo.places_on(
            session, end.isoformat(), province_codes=codes
        )
        places_prev = await acm_read_repo.places_on(
            session, prev_end.isoformat(), province_codes=codes
        )
        partners = None
        partners_prev = None
        if days in (30, 90, 365):
            if not codes:
                # Miền/tỉnh không khớp: views/places đã = 0 theo đường
                # daily với codes=[] nên partners = 0 cho nhất quán.
                partners = 0
                partners_note = (
                    "Miền/tỉnh đã chọn không khớp nhau (tỉnh không thuộc "
                    "miền) nên không có đối tác trong phạm vi."
                )
            else:
                as_of_p = await acm_read_repo.latest_top_partners_asof(
                    session, days, province_codes=codes
                )
                if as_of_p is not None:
                    partners = await acm_read_repo.count_partners_in_scope(
                        session, days, as_of_p, codes
                    )
                elif await acm_read_repo.latest_province_partners_asof(
                    session, days
                ) is not None:
                    # Đã sync theo tỉnh nhưng phạm vi này không có
                    # đối tác nào (vd tỉnh không có workspace).
                    partners = 0
                    partners_note = (
                        "Không có đối tác trong phạm vi đã chọn cho cửa sổ "
                        f"{days} ngày."
                    )
                else:
                    partners_note = (
                        "Chưa có dữ liệu đối tác theo tỉnh cho cửa sổ "
                        f"{days} ngày (đồng bộ theo tỉnh chưa chạy) nên "
                        "partners trả null."
                    )
        else:
            partners_note = (
                "partners (distinct toàn cửa sổ) chỉ có cho cửa sổ "
                "30/90/365 đã đồng bộ nên trả null với cửa sổ này."
            )
        provinces_total = (
            len(codes) if codes is not None
            else len(await dims_repo.list_provinces(session))
        )
        growth = None
        if prev_views:
            growth = round((cur_views - prev_views) * 100.0 / prev_views, 2)
        per_day = round(cur_views / days, 2) if days else 0
        per_minute = round(per_day / 1440, 2)
    cov_val = await acm_read_repo.provinces_covered_on(
        session, end.isoformat(), province_codes=codes
    )
    labels = {
        "places": await labels_repo.get_label(session, "metric", "places"),
        "partners": await labels_repo.get_label(session, "metric", "partners"),
    }
    note = (
        "Số liệu từ bảng ACM đã đồng bộ (views/places); connections/venues "
        "không có nguồn từ ACM nên không còn trả. places = địa điểm đã tạo "
        "tới cuối kỳ (kể cả không chạy QC), khác venues cũ. partners "
        "(distinct toàn cửa sổ) chỉ có cho cửa sổ 30/90/365 đã đồng bộ."
    )
    if codes is not None:
        if partners is not None:
            note += (
                " Số liệu đã thu hẹp theo miền/tỉnh đã chọn (views/places/"
                "provinces_covered/partners tính theo tỉnh trong phạm vi; "
                "partners = số workspace distinct từ dữ liệu top đối tác "
                "theo tỉnh đã đồng bộ, partners_prev chưa có nguồn theo "
                "tỉnh nên trả null)."
            )
            if partners_note:
                note += " " + partners_note
        else:
            note += (
                " Số liệu đã thu hẹp theo miền/tỉnh đã chọn (views/places/"
                "provinces_covered tính theo tỉnh trong phạm vi). "
                + (partners_note or "")
            )
    out = {
        "asOf": await asof(session),
        "window_days": days,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "places": places,
        "places_prev": places_prev,
        "partners": partners,
        "partners_prev": partners_prev,
        "provinces_covered": cov_val,
        "provinces_total": provinces_total,
        "growth_pct": growth,
        "per_day": per_day,
        "per_minute": per_minute,
        "labels": labels,
        "note": note,
    }
    if include_views:
        out["views"] = cur_views
        out["labels"]["views"] = await labels_repo.get_label(session, "metric", "views")
    if clamped:
        out["clamped"] = True
        out["note"] = note + f" Cửa sổ cắt về tối đa {max_days} ngày của tầng {identity.tier}."
    return out


async def timeseries(
    session: AsyncSession, identity: Identity, metric: str,
    from_s: str | None, to_s: str | None, region: str | None,
    province: str | None, venue_type: str | None, granularity: str,
) -> dict:
    """Chuỗi theo ngày/tuần/tháng + kỳ trước + chênh lệch % (BE 33).

    Chỉ metric=views có nguồn (acm_timeseries_daily /
    acm_province_daily / acm_category_daily); metric khác trả points
    rỗng + note. Lọc joint tỉnh/miền + loại địa điểm trả rỗng + note.
    """
    latest = await _require_data(session)
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    if granularity not in ("day", "week", "month"):
        raise invalid_param("granularity chỉ nhận day|week|month.")
    notes: list[str] = []
    if metric in _NO_SOURCE_METRICS:
        points: list[dict] = []
        notes.append(_NO_SOURCE_NOTE.format(metric=metric))
    else:
        if venue_type is not None and (province is not None or region is not None):
            points = []
            notes.append(_NO_JOINT_NOTE)
        else:
            codes = await _region_province_codes(session, region)
            cur_rows = {
                _period_key(r["period"]): int(r["v"] or 0)
                for r in await acm_read_repo.timeseries_views(
                    session, granularity, from_d, to_d, codes, province, venue_type
                )
            }
            # Kỳ trước: cửa sổ cùng độ dài ngay trước from_d. Căn theo THỨ TỰ
            # (điểm thứ i của kỳ này so với điểm thứ i của kỳ trước) vì nhãn
            # thời gian của 2 kỳ khác nhau.
            n_days = (datetime.date.fromisoformat(to_d) - datetime.date.fromisoformat(from_d)).days + 1
            prev_to = datetime.date.fromisoformat(from_d) - datetime.timedelta(days=1)
            prev_from = prev_to - datetime.timedelta(days=n_days - 1)
            prev_rows = {
                _period_key(r["period"]): int(r["v"] or 0)
                for r in await acm_read_repo.timeseries_views(
                    session, granularity,
                    prev_from.isoformat(), prev_to.isoformat(), codes, province, venue_type,
                )
            }
            prev_sorted = sorted(prev_rows)
            cur_sorted = sorted(cur_rows)
            prev_values = [prev_rows[prev_sorted[i]] if i < len(prev_sorted) else None
                           for i in range(len(cur_sorted))]
            points = []
            for i, period in enumerate(cur_sorted):
                value = cur_rows[period]
                prev_v = prev_values[i]
                diff = None
                if prev_v:
                    diff = round((value - prev_v) * 100.0 / prev_v, 2)
                points.append({"period": period, "value": value,
                               "prev_value": prev_v, "diff_pct": diff})
    out = {
        "asOf": await asof(session),
        "metric": metric,
        "label": await labels_repo.get_label(session, "metric", metric),
        "granularity": granularity,
        "from": from_d,
        "to": to_d,
        "points": points,
    }
    if clamped:
        out["clamped"] = True
        notes.append(
            f"Cửa sổ cắt về tối đa {policy.max_days(identity.tier)} ngày "
            f"của tầng {identity.tier}."
        )
    if notes:
        out["note"] = " ".join(notes)
    return out


async def breakdown(
    session: AsyncSession, identity: Identity, metric: str, by: str,
    split_by: str | None, from_s: str | None, to_s: str | None,
    region: str | None, province: str | None, venue_type: str | None,
) -> dict:
    """Breakdown tổng quát: metric x chiều (+ lọc), suy từ bảng acm_*.

    Chỉ metric=views có nguồn. by=province <- acm_province_daily,
    by=venue_type <- acm_category_daily (business_category map thẳng,
    C3 chưa chốt), by=region <- acm_mien_daily (B1: bảng tổng hợp sẵn,
    trả thêm provinces). Ngành/định dạng, split_by, lọc joint và metric
    không nguồn: trả rỗng + note (không bịa số).
    Ngưỡng gộp "Khác" áp theo cặp tương đương ACM: places < 5 HOẶC
    views < 1000 (hằng policy.THRESHOLD_* giữ nguyên tên).
    """
    latest = await _require_data(session)
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    if by in ("industry", "format"):
        return {
            "asOf": await asof(session), "metric": metric, "by": by,
            "label": await labels_repo.get_label(session, "metric", metric),
            "from": from_d, "to": to_d, "rows": [], "other": None, "total": 0,
            "note": "Chưa có dữ liệu theo ngành/định dạng từ ACM "
                    "(7 function không trả chiều này).",
        }
    if metric in _NO_SOURCE_METRICS:
        out = {
            "asOf": await asof(session), "metric": metric,
            "label": await labels_repo.get_label(session, "metric", metric),
            "by": by, "split_by": split_by, "from": from_d, "to": to_d,
            "rows": [], "other": None, "total": 0,
            "note": _NO_SOURCE_NOTE.format(metric=metric),
        }
        if clamped:
            out["clamped"] = True
            out["note"] += (
                f" Cửa sổ cắt về tối đa {policy.max_days(identity.tier)} ngày "
                f"của tầng {identity.tier}."
            )
        return out
    if split_by:
        if split_by not in acm_read_repo.BY_COLUMNS or split_by == by:
            raise invalid_param(
                "split_by phải là chiều khác 'by' (venue_type|province|region)."
            )
        return {
            "asOf": await asof(session), "metric": metric,
            "label": await labels_repo.get_label(session, "metric", metric),
            "by": by, "split_by": split_by, "from": from_d, "to": to_d,
            "rows": [], "other": None, "total": 0,
            "note": _NO_SPLIT_NOTE.format(split_by=split_by),
        }
    # Lọc joint tỉnh/miền×loại cần bảng joint theo views — chưa có.
    if venue_type is not None and by != "venue_type":
        return {
            "asOf": await asof(session), "metric": metric,
            "label": await labels_repo.get_label(session, "metric", metric),
            "by": by, "split_by": split_by, "from": from_d, "to": to_d,
            "rows": [], "other": None, "total": 0, "note": _NO_JOINT_NOTE,
        }
    if (province is not None or region is not None) and by == "venue_type":
        return {
            "asOf": await asof(session), "metric": metric,
            "label": await labels_repo.get_label(session, "metric", metric),
            "by": by, "split_by": split_by, "from": from_d, "to": to_d,
            "rows": [], "other": None, "total": 0, "note": _NO_JOINT_NOTE,
        }
    codes = await _region_province_codes(session, region)
    business_category = venue_type if by == "venue_type" else None
    raw = []
    for r in await acm_read_repo.breakdown_views(
        session, by, from_d, to_d, codes, province, business_category
    ):
        key = r["k1"]
        # Ngưỡng gộp đọc khóa "venues"/"connections" — đưa cặp tương
        # đương ACM (places/views) vào đúng 2 khóa đó rồi đổi tên lại
        # khi xuất response.
        row = {
            "key": key,
            "label": _UNLABELLED if key is None else await labels_repo.get_label(session, by, key),
            "value": int(r["v"] or 0),
            "connections": int(r["v"] or 0),
            "venues": int(r["places"] or 0),
            # B1: chỉ by=region có (từ acm_mien_daily); các chiều khác = 0.
            "provinces": int(r.get("provinces") or 0),
        }
        raw.append(row)
    kept, other = hexes_lib.apply_threshold(
        raw, policy.THRESHOLD_MIN_VENUES, policy.THRESHOLD_MIN_CONNECTIONS
    )
    total = sum(r["value"] for r in raw)
    for r in kept:
        r["share_pct"] = round(r["value"] * 100.0 / total, 2) if total else 0
    kept_out = []
    for r in kept:
        row_out = {"key": r["key"], "label": r["label"], "value": r["value"],
                   "views": r["connections"], "places": r["venues"],
                   "share_pct": r["share_pct"]}
        if by == "region":
            # B1: số tỉnh có số liệu của miền (từ acm_mien_daily).
            row_out["provinces"] = int(r.get("provinces") or 0)
        kept_out.append(row_out)
    other_out = None
    if other["grouped"]:
        other_value = total - sum(r["value"] for r in kept)
        other_out = {
            "key": "other", "label": "Khác",
            "value": other_value,
            "views": other["connections"], "places": other["venues"],
            "grouped": other["grouped"],
            "share_pct": round(other_value * 100.0 / total, 2) if total else 0,
        }
        if by == "region":
            other_out["provinces"] = (
                sum(int(r.get("provinces") or 0) for r in raw)
                - sum(int(r.get("provinces") or 0) for r in kept)
            )
    out = {
        "asOf": await asof(session),
        "metric": metric,
        "label": await labels_repo.get_label(session, "metric", metric),
        "by": by,
        "split_by": split_by,
        "from": from_d,
        "to": to_d,
        "rows": kept_out,
        "other": other_out,
        "total": total,
    }
    if clamped:
        out["clamped"] = True
        out["note"] = (
            f"Cửa sổ cắt về tối đa {policy.max_days(identity.tier)} ngày "
            f"của tầng {identity.tier}."
        )
    return out


async def hexes(
    session: AsyncSession, identity: Identity, res: int | None,
    bbox: tuple[float, float, float, float] | None, province: str | None,
    region: str | None, date_s: str | None,
) -> dict:
    """Heatmap (BE 35): Khách -> bong bóng theo tỉnh (views/places 1 ngày
    từ acm_province_daily); Lead -> ô H3 res 7/8 (KHÔNG có nguồn -> rỗng
    + note).

    Không bao giờ trả tọa độ: tỉnh chỉ có province code + số liệu.
    """
    latest = await _require_data(session)
    date = clamp_date(identity, latest, date_s)
    if identity.tier == "guest" or res is None:
        rows = await acm_read_repo.province_bubbles(session, date)
        # Lọc region/province theo MÃ TỈNH (province_bubbles group theo
        # province_code). ĐÃ SỬA 2026-12-08: bản cũ gọi
        # dims_repo.province_region(session, code) theo từng dòng —
        # hàm đó tra theo TÊN tỉnh nên luôn trả None với mã tỉnh, mọi
        # bong bóng bị loại khi lọc region; đồng thời là N+1 query.
        # Tính tập mã 1 lần qua _region_province_codes (mapping DATA).
        region_codes = None
        if region:
            region_codes = set(
                await _region_province_codes(session, region) or []
            )
        raw = []
        for r in rows:
            if region_codes is not None and r["province"] not in region_codes:
                continue
            if province and r["province"] != province:
                continue
            raw.append({
                "province": r["province"],
                "label": await labels_repo.get_label(session, "province", r["province"]),
                "connections": int(r["views"] or 0),
                "venues": int(r["places"] or 0),
            })
        kept, other = hexes_lib.apply_threshold(
            raw, policy.THRESHOLD_MIN_VENUES, policy.THRESHOLD_MIN_CONNECTIONS
        )
        total = sum(r["connections"] for r in raw)
        cells = []
        for r in kept:
            cells.append({
                "province": r["province"],
                "label": r["label"],
                "views": r["connections"],
                "places": r["venues"],
                "share_pct": round(r["connections"] * 100.0 / total, 2) if total else 0,
            })
        return {
            "asOf": await asof(session), "res": "province", "date": date,
            "cells": cells,
            "other": {"views": other["connections"], "places": other["venues"],
                      "grouped": other["grouped"]} if other["grouped"] else None,
        }
    # H3: quyền res đã kiểm tra ở router; không có nguồn từ ACM.
    return {
        "asOf": await asof(session), "res": res, "date": date, "cells": [],
        "other": None,
        "note": _NO_H3_NOTE.format(res=res),
    }


async def places_by_category_mien(
    session: AsyncSession, identity: Identity, date_s: str | None,
    region: str | None = None, province: str | None = None,
) -> dict:
    """B2 — ma trận địa điểm theo loại × miền, 1 ngày (acm_places_category_mien).

    Tier: views mở cho cả 3 tầng (quyết định 2026-12-07 — đảo ngược
    khóa B2/B3/B4 cho guest 2026-12-04).
    Ngày mặc định = ngày mới nhất của chính bảng này; ngày yêu cầu kẹp
    vào cửa sổ tầng như hexes (clamp_date).

    region: thu hẹp cột miền — mien = nhãn data_labels của miền đó
    (vd Bac -> "Miền Bắc"). province: KHÔNG có chiều tỉnh trong bảng
    nguồn (chỉ có ngày/loại/miền) nên param được nhận (validate) nhưng
    không thu hẹp số liệu — trả note nói rõ, không bịa.
    """
    latest = await acm_read_repo.latest_places_category_mien_date(session)
    if latest is None:
        raise NoDataError("Chưa có dữ liệu địa điểm theo loại × miền trong DB.")
    date = clamp_date(identity, latest, date_s)
    notes: list[str] = []
    if region is None:
        rows = await acm_read_repo.places_by_category_mien(session, date)
    else:
        mien = await _mien_label(session, region)
        if mien is None:
            rows = []
            notes.append(
                f"Không có nhãn miền cho region={region} trong data_labels "
                "(chưa seed) nên ma trận trả rỗng."
            )
        else:
            rows = await acm_read_repo.places_by_category_mien(
                session, date, mien=mien
            )
    if province is not None:
        notes.append(
            "Ma trận loại × miền không có chiều tỉnh — bảng nguồn "
            "acm_places_category_mien chỉ có (ngày, loại, miền). Lọc tỉnh "
            "được nhận nhưng không thu hẹp số liệu; muốn xem 1 tỉnh hãy "
            "dùng B4 / breakdown by=province."
        )
    out = {
        "asOf": await asof(session),
        "date": date,
        "rows": rows,
    }
    if notes:
        out["note"] = " ".join(notes)
    return out


async def top_partners(
    session: AsyncSession, identity: Identity, window_days: int,
    region: str | None = None, province: str | None = None,
) -> dict:
    """B3 — top đối tác hạ tầng theo lượt xem, 1 cửa sổ đã sync
    (acm_top_partners_window).

    Tier: views mở cho cả 3 tầng (quyết định 2026-12-07 — đảo ngược
    khóa B2/B3/B4 cho guest 2026-12-04).
    window_days chỉ nhận 30/90/365
    (đúng 3 cửa sổ sync); as_of = ngày sync mới nhất của cửa sổ đó.

    region/province: thu hẹp theo tỉnh trong phạm vi — cộng views/places
    của mỗi workspace theo tỉnh rồi xếp hạng lại theo tổng views
    (top 10). Không lọc: hàng toàn quốc, rank đã sync. Miền/tỉnh không
    khớp nhau hoặc chưa sync theo tỉnh -> partners rỗng + note (không
    rơi về toàn quốc).
    """
    if window_days not in (30, 90, 365):
        raise invalid_param("window_days chỉ nhận 30|90|365.")
    if region is None and province is None:
        as_of = await acm_read_repo.latest_top_partners_asof(session, window_days)
        if as_of is None:
            raise NoDataError(
                f"Chưa có dữ liệu top đối tác cho cửa sổ {window_days} ngày."
            )
        return {
            "asOf": await asof(session),
            "window_days": window_days,
            "as_of": as_of,
            "partners": await acm_read_repo.top_partners(session, window_days, as_of),
        }
    codes = await _filter_codes(session, region, province)
    as_of = await acm_read_repo.latest_top_partners_asof(
        session, window_days, province_codes=codes
    )
    if as_of is None:
        # Chưa có hàng theo tỉnh trong phạm vi: phân biệt 'phạm vi thật
        # sự không có đối tác' (đã sync theo tỉnh) với 'chưa sync theo
        # tỉnh' (chỉ có hàng toàn quốc của sync cũ) — partners rỗng cả
        # hai trường hợp, không rơi về toàn quốc.
        as_of_any_prov = await acm_read_repo.latest_province_partners_asof(
            session, window_days
        )
        as_of_national = await acm_read_repo.latest_top_partners_asof(
            session, window_days
        )
        as_of = as_of_any_prov or as_of_national
        if as_of is None:
            raise NoDataError(
                f"Chưa có dữ liệu top đối tác cho cửa sổ {window_days} ngày."
            )
        if not codes:
            note = (
                "Miền/tỉnh đã chọn không khớp nhau (tỉnh không thuộc "
                "miền) nên không có đối tác trong phạm vi."
            )
        elif as_of_any_prov is not None:
            note = (
                "Không có đối tác trong phạm vi đã chọn cho cửa sổ này."
            )
        else:
            note = (
                "Chưa có dữ liệu đối tác theo tỉnh cho cửa sổ này "
                "(đồng bộ theo tỉnh chưa chạy) nên trả rỗng."
            )
        return {
            "asOf": await asof(session),
            "window_days": window_days,
            "as_of": as_of,
            "partners": [],
            "note": note,
        }
    partners = await acm_read_repo.top_partners(
        session, window_days, as_of, province_codes=codes
    )
    return {
        "asOf": await asof(session),
        "window_days": window_days,
        "as_of": as_of,
        "partners": partners,
        "note": (
            "Top đối tác đã thu hẹp theo miền/tỉnh đã chọn: cộng "
            "views/places của mỗi workspace theo tỉnh trong phạm vi rồi "
            "xếp hạng lại theo tổng views (top 10)."
        ),
    }


async def top_provinces(
    session: AsyncSession, identity: Identity, from_s: str | None,
    to_s: str | None, limit: int,
    region: str | None = None, province: str | None = None,
) -> dict:
    """B4 — leaderboard tỉnh theo lượt xem TRONG CỬA SỔ (acm_province_daily).

    Bảng chuẩn tran 2026-12-04 15:32 (mục 7): rank tính lại từ tổng
    views cửa sổ (rank 1 = views cao nhất), KHÔNG lấy rank ngày lẻ.
    Cửa sổ mặc định 30 ngày gần nhất (như breakdown), kẹp theo tầng.
    Tier: views mở cho cả 3 tầng (quyết định 2026-12-07 — đảo ngược
    khóa B2/B3/B4 cho guest 2026-12-04).
    limit đã clamp 1..34 ở router (34 tỉnh).

    region: chỉ các tỉnh trong miền đó; province: chỉ tỉnh đó (mã tỉnh
    đã normalize); cả hai: giao của hai tập.
    """
    latest = await acm_read_repo.latest_province_daily_date(session)
    if latest is None:
        raise NoDataError("Chưa có dữ liệu tỉnh trong DB.")
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    codes = await _filter_codes(session, region, province)
    provinces = await acm_read_repo.top_provinces_window(
        session, from_d, to_d, limit, province_codes=codes
    )
    out = {
        "asOf": await asof(session),
        "from": from_d,
        "to": to_d,
        "provinces": provinces,
    }
    if clamped:
        out["clamped"] = True
        out["note"] = (
            f"Cửa sổ cắt về tối đa {policy.max_days(identity.tier)} ngày "
            f"của tầng {identity.tier}."
        )
    return out


async def meta(session: AsyncSession, locale: str = "vi") -> dict:
    """Danh sách chiều + nhãn.

    Tỉnh + loại địa điểm lấy từ bảng sync ngày mới nhất (places ngày đó
    làm count); ngành/định dạng giữ bảng app DB seed như cũ; metric list
    + ngưỡng giữ hằng số policy.py. Không raise NoDataError khi chưa
    sync (như cũ): tỉnh/loại trả rỗng, asOf status "empty".
    """
    latest = await _latest_date(session)
    if latest is None:
        venue_types: list[dict] = []
        provinces: list[dict] = []
    else:
        venue_types = [
            {"code": r["business_category"],
             "label": await labels_repo.get_label(
                 session, "venue_type", r["business_category"], locale),
             "count": int(r["places"] or 0)}
            for r in await acm_read_repo.meta_categories(session, latest)
            if r["business_category"] is not None
        ]
        region_by_province = {
            r[0]: r[1] for r in await dims_repo.list_provinces(session)
        }
        provinces = [
            {
                "code": r["province_code"],
                # Nhãn tỉnh: data_labels thắng (override của admin); chưa có
                # nhãn seed cho mã tỉnh v2 (vd "100000") thì dùng tên tỉnh
                # đã sync từ ACM, cuối cùng mới trả chính mã — filter URL
                # vẫn lọc theo province_code, chỉ hiển thị là tên.
                "label": (
                    await labels_repo.get_label_or_none(
                        session, "province", r["province_code"], locale
                    )
                    or r["province_name"]
                    or r["province_code"]
                ),
                "region": region_by_province.get(
                    r["province_code"], r["region_name"] or r["mien"]),
                "places": int(r["places"] or 0),
            }
            for r in await acm_read_repo.meta_provinces(session, latest)
        ]
    industries = [{"code": name, "label": name} for name in await dims_repo.list_industries(session)]
    formats = [{"code": name, "label": name} for name in await dims_repo.list_ad_formats(session)]
    metrics = [
        {"key": k, "label": await labels_repo.get_label(session, "metric", k, locale), "min_tier": v}
        for k, v in policy.METRIC_MIN_TIER.items()
    ]
    return {
        "asOf": await asof(session),
        "metrics": metrics,
        "dimensions": {
            "venue_types": venue_types,
            "provinces": provinces,
            "regions": await labels_repo.list_for_dim(session, "region", locale),
            "industries": industries,
            "formats": formats,
        },
        "thresholds": {
            "min_venues": policy.THRESHOLD_MIN_VENUES,
            "min_connections": policy.THRESHOLD_MIN_CONNECTIONS,
        },
        "matrix_note": "Ma trận mở khoá §6.3 là bản đề xuất, chờ duyệt (D-R2-01).",
    }


# --- Culture Points (Wikidata, CC0) ---------------------------------------
# Mở cho guest như views. TRẢ TỌA ĐỘ THÔ — khác quy tắc hexes (không trả
# tọa độ thô): di tích/bảo tàng/đình làng là địa điểm CÔNG KHAI, tọa độ
# của chúng vốn công khai trên Wikidata; hexes là dữ liệu địa điểm kinh
# doanh tổng hợp nên chỉ trả ô H3. Phân biệt này đã ghi trong
# docs/culture-points-wikidata.md.

CULTURE_ATTRIBUTION = "Wikidata, CC0"
_CRAFT_EMPTY_NOTE = (
    "Làng nghề chưa có điểm nào: trên Wikidata chỉ có 4 item tên "
    "'Làng nghề' ở Việt Nam và không item nào có tọa độ (P625) nên "
    "không vẽ được lên bản đồ — xem docs/culture-points-wikidata.md."
)


def _app_name_for_acm_name(acm_name: str, by_norm: dict[str, str]) -> str | None:
    """Tên tỉnh ACM ('Thành phố Hồ Chí Minh') -> tên tỉnh app ('Ho Chi Minh').

    So khớp bằng norm() sau khi bỏ tiền tố hành chính — cùng logic với
    params._code_for_province_name nhưng chiều ngược (mã -> tên).
    """
    want = norm(acm_name)
    if want in by_norm:
        return by_norm[want]
    for prefix in ("thanhpho", "tinh"):
        if want.startswith(prefix):
            return by_norm.get(want[len(prefix):])
    return None


async def _province_names_for_codes(
    session: AsyncSession, codes: list[str]
) -> list[str]:
    """Mã tỉnh ACM -> tên tỉnh app (qua acm_province_daily).

    Rỗng khi ACM chưa sync — caller fallback theo bảng provinces.
    """
    if not codes:
        return []
    try:
        app_names = await provinces_repo.list_province_names(session)
    except Exception:
        return []
    by_norm = {norm(name): name for name in app_names}
    out: list[str] = []
    for row in await acm_read_repo.list_province_code_names(session):
        if row["province_code"] not in codes:
            continue
        name = _app_name_for_acm_name(row["province_name"], by_norm)
        if name and name not in out:
            out.append(name)
    return out


async def _region_province_names(session: AsyncSession, region: str) -> list[str]:
    """Tên tỉnh app thuộc 1 miền (bảng provinces, region Bac/Trung/Nam)."""
    return list(
        (
            await session.execute(
                select(Province.province).where(Province.region == region)
            )
        )
        .scalars()
        .all()
    )


def _part_condition(codes: list[str], names: list[str]):
    """Điều kiện lọc cho 1 chiều (region HOẶC province): khớp theo mã
    ACM hoặc theo tên tỉnh app — dòng sync trước khi ACM có dữ liệu có
    province_code NULL nhưng vẫn khớp theo tên. Cả hai đều rỗng ->
    False (fail-closed: không khớp dòng nào) thay vì bỏ lọc."""
    ors = []
    if codes:
        ors.append(CulturePoint.province_code.in_(codes))
    if names:
        ors.append(CulturePoint.province.in_(names))
    if not ors:
        return False
    if len(ors) == 1:
        return ors[0]
    return or_(*ors)


async def culture_points(
    session: AsyncSession,
    region: str | None = None,
    province: str | None = None,
    culture_type: str | None = None,
) -> dict:
    """GET /v1/culture-points: điểm văn hóa công khai từ Wikidata.

    region/province đã normalize (region Bac/Trung/Nam, province là mã
    tỉnh ACM). Lọc region resolve qua _region_province_codes (DATA
    region_mappings + acm_province_daily) HỢP với tên tỉnh app của miền
    (bảng provinces) — ACM sync 1 phần cũng không sót tỉnh. Dòng
    province NULL (Wikidata thiếu P131 / không map được) chỉ khớp khi
    KHÔNG lọc tỉnh/miền.
    Bảng rỗng (chưa sync lần nào) -> NoDataError 503 như các endpoint
    /v1 khác; lọc ra 0 dòng là 200 + total 0 (vd craft_village).
    """
    conditions = []
    if culture_type is not None:
        conditions.append(CulturePoint.type == culture_type)
    if region is not None:
        codes = await _region_province_codes(session, region)
        names = await _province_names_for_codes(session, codes or [])
        # Luôn hợp thêm tên tỉnh app của miền (bảng provinces): ACM có
        # thể mới sync 1 phần — chỉ dựa vào mã ACM sẽ sót tỉnh chưa có
        # trong acm_province_daily (vd test chỉ seed 3 tỉnh).
        names = sorted(set(names) | set(await _region_province_names(session, region)))
        conditions.append(_part_condition(codes or [], names))
    if province is not None:
        names = await _province_names_for_codes(session, [province])
        conditions.append(_part_condition([province], names))

    latest = (
        await session.execute(select(func.max(CulturePoint.retrieved_at)))
    ).scalar()
    if latest is None:
        raise NoDataError(
            "Chưa có dữ liệu Culture Points — chạy `python -m app.sync_culture`."
        )
    as_of = latest.date().isoformat() if hasattr(latest, "date") else str(latest)
    stmt = (
        select(CulturePoint)
        .where(*conditions)
        .order_by(CulturePoint.type, CulturePoint.name)
    )
    rows = (await session.execute(stmt)).scalars().all()
    result: dict = {
        "asOf": as_of,
        "total": len(rows),
        "points": [
            {
                "qid": r.qid,
                "name": r.name,
                "type": r.type,
                "province_code": r.province_code,
                "lat": r.lat,
                "lng": r.lng,
                "admin_unit": r.admin_unit,
                "source_url": r.source_url,
            }
            for r in rows
        ],
        "attribution": CULTURE_ATTRIBUTION,
    }
    if culture_type == "craft_village" and not rows:
        result["note"] = _CRAFT_EMPTY_NOTE
    return result
