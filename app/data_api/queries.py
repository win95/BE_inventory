"""Tầng truy vấn dữ liệu cho /v1/* (BE 31-35) — REWIRE Phase 1.5 sang bảng acm_*."""

import datetime

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core import config
from ..core.exceptions import NoDataError, invalid_param
from ..dependencies.auth import Identity
from ..models import CulturePoint, Province, TransportPoint
from ..permissions import policy
from ..repositories import acm_read_repo, dims_repo
from ..repositories import labels as labels_repo
from ..repositories import provinces as provinces_repo
from ..repositories import region_mappings as region_mappings_repo
from ..utils.fold import norm
from . import hexes as hexes_lib
from .category_groups import ALL_GROUP_CATEGORIES, expand_category

# Re-export để router bắt queries.NoDataError như cũ (class gốc ở core).
__all__ = ["NoDataError"]

# Metric đã biết tên nhưng KHÔNG có nguồn views từ bảng sync: endpoint
# trả rỗng thay vì 400.
_NO_SOURCE_METRICS = frozenset(
    {"connections", "venues", "partners", "connections_per_venue"}
)
_UNLABELLED = "Chưa có nhãn"
# Guest + granularity=month (Explorer): tối đa 92 ngày = 3 tháng lịch (service call).
_GUEST_MONTH_MAX_DAYS = 92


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
    default_days: int, max_days: int | None = None,
) -> tuple[str, str, bool]:
    """Cắt cửa sổ về giới hạn tầng; max_days override khi caller nới riêng (service call)."""
    latest_d = datetime.date.fromisoformat(latest)
    if max_days is None:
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
    """Một ngày (hexes ?date=) kẹp vào cửa sổ tầng [latest - max_days + 1, latest]."""
    latest_d = datetime.date.fromisoformat(latest)
    if not date_s:
        return latest
    d = _parse_date(date_s)
    if d is None:
        raise invalid_param("date phải dạng YYYY-MM-DD.")
    min_d = latest_d - datetime.timedelta(days=policy.max_days(identity.tier) - 1)
    return min(max(d, min_d), latest_d).isoformat()


def clamp_window_days(identity: Identity, window_days: int) -> tuple[int, bool]:
    """Khung chuẩn D7/D30/D90/D365 kẹp về khung lớn nhất tầng được xem (service call)."""
    allowed = [w for w in policy.WINDOW_DAYS if w <= policy.max_days(identity.tier)]
    clamped_days = min(window_days, max(allowed))
    return clamped_days, clamped_days != window_days


def _month_window(month: str | None) -> tuple[str | None, str | None]:
    """month YYYY-MM -> (from, to) ngày đầu/cuối tháng (service call)."""
    if month is None:
        return None, None
    year, mon = int(month[:4]), int(month[5:7])
    start = datetime.date(year, mon, 1)
    end = (start + datetime.timedelta(days=32)).replace(day=1) - datetime.timedelta(days=1)
    return start.isoformat(), end.isoformat()


def _bucket_keys(granularity: str, start: str, end: str) -> list[str]:
    """Mọi bucket day/week/month giao cửa sổ, để zero-fill điểm thiếu (service call)."""
    start_d, end_d = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end)
    keys: list[str] = []
    if granularity == "month":
        cur = start_d.replace(day=1)
        while cur <= end_d:
            keys.append(cur.strftime("%Y-%m"))
            cur = (cur + datetime.timedelta(days=32)).replace(day=1)
        return keys
    cur = start_d
    step = 1
    if granularity == "week":
        cur = start_d - datetime.timedelta(days=start_d.weekday())
        step = 7
    while cur <= end_d:
        keys.append(cur.isoformat())
        cur += datetime.timedelta(days=step)
    return keys


async def _region_province_codes(
    session: AsyncSession, region: str | None
) -> list[str] | None:
    """region (Bac/Trung/Nam) -> mã tỉnh ACM (province_code)."""
    if region is None:
        return None
    names = await region_mappings_repo.names_for_region(session, region)
    if not names:
        return []
    return await acm_read_repo.province_codes_by_region_names(session, names)


async def _filter_codes(
    session: AsyncSession, region: str | None, province: str | None,
) -> list[str] | None:
    """Tập mã tỉnh hiệu lực cho filter region/province (snapshot, B4)."""
    if region is None and province is None:
        return None
    codes = await _region_province_codes(session, region)
    if province is None:
        return codes
    if codes is None:
        return [province]
    return [province] if province in codes else []


async def _mien_label(session: AsyncSession, region: str) -> str | None:
    """Nhãn mien của 1 miền theo data_labels (vd Bac -> "Miền Bắc")."""
    return await labels_repo.get_label_or_none(session, "region", region)


async def _partners_in_scope(
    session: AsyncSession, days: int, codes: list[str] | None,
) -> int | None:
    """partners distinct trong phạm vi từ top-partners window (repo call)."""
    if days not in policy.WINDOW_DAYS:
        return None
    if codes is not None and not codes:
        # Miền/tỉnh không khớp: views/places đã = 0 theo đường
        # daily với codes=[] nên partners = 0 cho nhất quán.
        return 0
    # codes=None là toàn quốc (hàng province_code=''), khác
    # codes=[] không khớp ở trên (repo call).
    as_of_p = await acm_read_repo.latest_top_partners_asof(
        session, days, province_codes=codes
    )
    if as_of_p is not None:
        return await acm_read_repo.count_partners_in_scope(
            session, days, as_of_p, codes or [""]
        )
    if codes and await acm_read_repo.latest_province_partners_asof(
        session, days
    ) is not None:
        # Đã sync theo tỉnh nhưng phạm vi này không có đối tác nào.
        return 0
    return None


async def snapshot(
    session: AsyncSession, identity: Identity, days: int,
    include_views: bool = True,
    region: str | None = None, province: str | None = None,
    category: str | None = None, month: str | None = None,
    from_s: str | None = None, to_s: str | None = None,
) -> dict:
    """Tổng trong cửa sổ + tăng trưởng kỳ trước, lọc category/month (service call)."""
    latest = await _require_data(session)
    month_from, month_to = _month_window(month)
    from_s = from_s or month_from
    to_s = to_s or month_to
    if from_s is not None or to_s is not None:
        from_d, to_d, clamped = clamp_window(
            identity, latest, from_s, to_s, max(days, 1)
        )
        start = datetime.date.fromisoformat(from_d)
        end = datetime.date.fromisoformat(to_d)
        days = (end - start).days + 1
    else:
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
    if category is not None:
        return await _snapshot_category(
            session, identity, days, start, end, prev_start, prev_end,
            codes, category, include_views, clamped,
        )
    kpi = None
    scope_kpi = None
    if codes is None and end.isoformat() == latest:
        kpi = await acm_read_repo.kpi_window(session, days, end.isoformat())
    elif codes and days in policy.WINDOW_DAYS and end.isoformat() == latest:
        # Lọc tỉnh/miền + cửa sổ chuẩn: views/places từ KPI window
        # theo tỉnh (không phụ thuộc views daily); thiếu hàng tỉnh
        # nào thì scope_kpi None -> fallback đường daily như cũ.
        scope_kpi = await acm_read_repo.kpi_window_scope(
            session, days, end.isoformat(), codes,
            region=region, province=province,
        )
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
    elif scope_kpi is not None:
        cur_views = scope_kpi["views"]
        places = scope_kpi["places"]
        places_prev = scope_kpi["places_prev"]
        # partners giữ đường distinct từ top-partners window (không
        # cộng hàng tỉnh của KPI window — workspace nhiều tỉnh sẽ
        # double-count); partners_prev vẫn null như đường daily.
        partners = await _partners_in_scope(session, days, codes)
        partners_prev = None
        provinces_total = len(codes)
        growth = None
        if scope_kpi["views_prev"]:
            growth = round(
                (cur_views - scope_kpi["views_prev"]) * 100.0
                / scope_kpi["views_prev"],
                2,
            )
        per_day = round(cur_views / days, 2) if days else 0
        per_minute = round(per_day / 1440, 2)
    else:
        cur_views = await acm_read_repo.views_total(
            session, start.isoformat(), end.isoformat(),
            province_codes=codes,
        )
        prev_views = await acm_read_repo.views_total(
            session, prev_start.isoformat(), prev_end.isoformat(),
            province_codes=codes,
        )
        stock_day = await acm_read_repo.latest_province_day_on_or_before(
            session, end.isoformat()
        )
        places = await acm_read_repo.places_on(
            session, stock_day or end.isoformat(), province_codes=codes
        )
        prev_stock_day = await acm_read_repo.latest_province_day_on_or_before(
            session, prev_end.isoformat()
        )
        places_prev = await acm_read_repo.places_on(
            session, prev_stock_day or prev_end.isoformat(), province_codes=codes
        )
        partners = await _partners_in_scope(session, days, codes)
        partners_prev = None
        provinces_total = (
            len(codes) if codes is not None
            else len(await dims_repo.list_provinces(session))
        )
        growth = None
        if prev_views:
            growth = round((cur_views - prev_views) * 100.0 / prev_views, 2)
        per_day = round(cur_views / days, 2) if days else 0
        per_minute = round(per_day / 1440, 2)
    cov_day = await acm_read_repo.latest_province_day_on_or_before(
        session, end.isoformat()
    )
    cov_val = await acm_read_repo.provinces_covered_on(
        session, cov_day or end.isoformat(), province_codes=codes
    )
    labels = {
        "places": await labels_repo.get_label(session, "metric", "places"),
        "partners": await labels_repo.get_label(session, "metric", "partners"),
    }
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
    }
    if include_views:
        out["views"] = cur_views
        out["labels"]["views"] = await labels_repo.get_label(session, "metric", "views")
    if clamped:
        out["clamped"] = True
    return out


async def _snapshot_category(
    session, identity, days, start, end, prev_start, prev_end,
    codes, category, include_views, clamped,
) -> dict:
    """Snapshot lọc category: daily/joint, null khi chưa sync joint (service call)."""
    kpi = await acm_read_repo.category_kpi(
        session, start.isoformat(), end.isoformat(),
        prev_start.isoformat(), prev_end.isoformat(), category,
        province_codes=codes,
    )
    has = kpi["has_data"]
    cur_views = kpi["views"] if has else None
    growth = None
    if has and kpi["views_prev"]:
        growth = round((cur_views - kpi["views_prev"]) * 100.0 / kpi["views_prev"], 2)
    per_day = round(cur_views / days, 2) if has and days else None
    provinces_total = (
        len(codes) if codes is not None
        else len(await dims_repo.list_provinces(session))
    )
    cov_val = kpi["provinces_covered"]
    labels = {
        "places": await labels_repo.get_label(session, "metric", "places"),
        "partners": await labels_repo.get_label(session, "metric", "partners"),
    }
    out = {
        "asOf": await asof(session),
        "window_days": days,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "places": kpi["places"] if has else None,
        "places_prev": kpi["places_prev"],
        "partners": kpi["partners"] if has else None,
        "partners_prev": kpi["partners_prev"],
        "provinces_covered": cov_val,
        "provinces_total": provinces_total,
        "growth_pct": growth,
        "per_day": per_day,
        "per_minute": round(per_day / 1440, 2) if per_day is not None else None,
        "labels": labels,
    }
    if include_views:
        out["views"] = cur_views
        out["labels"]["views"] = await labels_repo.get_label(session, "metric", "views")
    if clamped:
        out["clamped"] = True
    return out


async def timeseries(
    session: AsyncSession, identity: Identity, metric: str,
    from_s: str | None, to_s: str | None, region: str | None,
    province: str | None, venue_type: str | None, granularity: str,
    month: str | None = None,
) -> dict:
    """Chuỗi ngày/tuần/tháng + kỳ trước, lọc joint + zero-fill (service call)."""
    latest = await _require_data(session)
    month_from, month_to = _month_window(month)
    from_s = from_s or month_from
    to_s = to_s or month_to
    # Guest xem 3 cột tháng: nới trần 30 -> 92 ngày, chỉ granularity=month (service call).
    guest_month = identity.tier == "guest" and granularity == "month"
    from_d, to_d, clamped = clamp_window(
        identity, latest, from_s, to_s, 30,
        max_days=_GUEST_MONTH_MAX_DAYS if guest_month else None,
    )
    if granularity not in ("day", "week", "month"):
        raise invalid_param("granularity chỉ nhận day|week|month.")
    if metric in _NO_SOURCE_METRICS:
        points: list[dict] = []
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
        # Zero-fill mọi bucket của cửa sổ: daily scoped sync thưa
        # (ACM_SYNC_DAYS) nên thiếu bucket là 0, không phải mất điểm.
        cur_sorted = _bucket_keys(granularity, from_d, to_d)
        prev_sorted = _bucket_keys(
            granularity, prev_from.isoformat(), prev_to.isoformat()
        )
        prev_values = [prev_rows.get(prev_sorted[i], 0) if i < len(prev_sorted) else None
                       for i in range(len(cur_sorted))]
        points = []
        for i, period in enumerate(cur_sorted):
            value = cur_rows.get(period, 0)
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
    return out


async def breakdown(
    session: AsyncSession, identity: Identity, metric: str, by: str,
    split_by: str | None, from_s: str | None, to_s: str | None,
    region: str | None, province: str | None, venue_type: str | None,
    month: str | None = None,
) -> dict:
    """Breakdown metric x chiều (+ lọc joint/month) từ bảng acm_* (service call)."""
    latest = await _require_data(session)
    month_from, month_to = _month_window(month)
    from_s = from_s or month_from
    to_s = to_s or month_to
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    if by in ("industry", "format"):
        return {
            "asOf": await asof(session), "metric": metric, "by": by,
            "label": await labels_repo.get_label(session, "metric", metric),
            "from": from_d, "to": to_d, "rows": [], "other": None, "total": 0,
        }
    if metric in _NO_SOURCE_METRICS:
        out = {
            "asOf": await asof(session), "metric": metric,
            "label": await labels_repo.get_label(session, "metric", metric),
            "by": by, "split_by": split_by, "from": from_d, "to": to_d,
            "rows": [], "other": None, "total": 0,
        }
        if clamped:
            out["clamped"] = True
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
        }
    codes = await _region_province_codes(session, region)
    business_category = venue_type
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
    return out


async def hexes(
    session: AsyncSession, identity: Identity, res: int | None,
    bbox: tuple[float, float, float, float] | None, province: str | None,
    region: str | None, date_s: str | None,
    category: str | None = None, month: str | None = None,
) -> dict:
    """Heatmap (BE 35): Khách -> bong bóng theo tỉnh (views/places 1 ngày"""
    latest = await _require_data(session)
    if date_s is None and month is not None:
        date_s = _month_window(month)[1]
    date = clamp_date(identity, latest, date_s)
    if identity.tier == "guest" or res is None:
        if category is not None:
            rows = await acm_read_repo.province_bubbles_category(
                session, date, category
            )
        else:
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
    }


async def places_by_category_mien(
    session: AsyncSession, identity: Identity, date_s: str | None,
    region: str | None = None, province: str | None = None,
    category: str | None = None, month: str | None = None,
) -> dict:
    """B2 — places loại x miền/tỉnh, lọc category/month (service call)."""
    latest = await acm_read_repo.latest_places_category_mien_date(session)
    if latest is None:
        raise NoDataError("Chưa có dữ liệu địa điểm theo loại × miền trong DB.")
    if date_s is None and month is not None:
        date_s = _month_window(month)[1]
    date = clamp_date(identity, latest, date_s)
    if province is not None:
        codes = await _filter_codes(session, region, province)
        if not codes:
            rows = []
        else:
            joint_day, rows = await acm_read_repo.places_by_category_province(
                session, date, province, business_category=category
            )
            if joint_day is not None:
                date = joint_day
    elif region is None:
        rows = await acm_read_repo.places_by_category_mien(
            session, date, business_category=expand_category(category)
        )
    else:
        mien = await _mien_label(session, region)
        if mien is None:
            rows = []
        else:
            rows = await acm_read_repo.places_by_category_mien(
                session, date, mien=mien, business_category=expand_category(category)
            )
    out = {
        "asOf": await asof(session),
        "date": date,
        "rows": rows,
    }
    return out


async def _partners_totals(
    session: AsyncSession, window_days: int, as_of: str,
    category: str | None, province_codes: list[str] | None = None,
) -> dict:
    """total (6 nhóm) + total_in_category, cùng scope/as_of với list (service call)."""
    return await acm_read_repo.top_partners_totals(
        session, window_days, as_of, ALL_GROUP_CATEGORIES,
        category_categories=expand_category(category),
        province_codes=province_codes,
    )


async def top_partners(
    session: AsyncSession, identity: Identity, window_days: int,
    region: str | None = None, province: str | None = None,
    category: str | None = None, month: str | None = None,
) -> dict:
    """B3 — top đối tác hạ tầng theo lượt xem, 1 cửa sổ đã sync"""
    if window_days not in policy.WINDOW_DAYS:
        raise invalid_param("window_days chỉ nhận 7|30|90|365.")
    # Clamp cửa sổ theo tầng như snapshot (guest 30 / lead 90 / account 365).
    window_days, clamped = clamp_window_days(identity, window_days)
    month_from, month_to = _month_window(month)
    if region is None and province is None:
        as_of = await acm_read_repo.latest_top_partners_asof(
            session, window_days, as_of_max=month_to
        )
        if as_of is None or (month_from is not None and as_of < month_from):
            if month is None:
                raise NoDataError(
                    f"Chưa có dữ liệu top đối tác cho cửa sổ {window_days} ngày."
                )
            out = {
                "asOf": await asof(session),
                "window_days": window_days,
                "as_of": month_to,
                "partners": [],
                "total": 0,
                "total_in_category": 0,
            }
            if clamped:
                out["clamped"] = True
            return out
        out = {
            "asOf": await asof(session),
            "window_days": window_days,
            "as_of": as_of,
            "partners": await acm_read_repo.top_partners(
                session, window_days, as_of, business_category=expand_category(category)
            ),
            **await _partners_totals(session, window_days, as_of, category),
        }
        if clamped:
            out["clamped"] = True
        return out
    codes = await _filter_codes(session, region, province)
    as_of = await acm_read_repo.latest_top_partners_asof(
        session, window_days, province_codes=codes, as_of_max=month_to
    )
    if month_from is not None and (as_of is None or as_of < month_from):
        out = {
            "asOf": await asof(session),
            "window_days": window_days,
            "as_of": month_to,
            "partners": [],
            "total": 0,
            "total_in_category": 0,
        }
        if clamped:
            out["clamped"] = True
        return out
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
        out = {
            "asOf": await asof(session),
            "window_days": window_days,
            "as_of": as_of,
            "partners": [],
            "total": 0,
            "total_in_category": 0,
        }
        if clamped:
            out["clamped"] = True
        return out
    partners = await acm_read_repo.top_partners(
        session, window_days, as_of, province_codes=codes,
        business_category=expand_category(category),
    )
    out = {
        "asOf": await asof(session),
        "window_days": window_days,
        "as_of": as_of,
        "partners": partners,
        **await _partners_totals(
            session, window_days, as_of, category, province_codes=codes
        ),
    }
    if clamped:
        out["clamped"] = True
    return out


async def top_provinces(
    session: AsyncSession, identity: Identity, from_s: str | None,
    to_s: str | None, limit: int,
    region: str | None = None, province: str | None = None,
    category: str | None = None, month: str | None = None,
) -> dict:
    """B4 — leaderboard tỉnh trong cửa sổ, lọc category/month (service call)."""
    latest = await acm_read_repo.latest_province_daily_date(session)
    if latest is None:
        raise NoDataError("Chưa có dữ liệu tỉnh trong DB.")
    month_from, month_to = _month_window(month)
    from_s = from_s or month_from
    to_s = to_s or month_to
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    codes = await _filter_codes(session, region, province)
    if category is not None:
        provinces = await acm_read_repo.top_provinces_category(
            session, from_d, to_d, limit, category, province_codes=codes
        )
        out = {
            "asOf": await asof(session),
            "from": from_d,
            "to": to_d,
            "provinces": provinces,
        }
        if clamped:
            out["clamped"] = True
        return out
    window_days = (
        datetime.date.fromisoformat(to_d) - datetime.date.fromisoformat(from_d)
    ).days + 1
    provinces = None
    if window_days in policy.WINDOW_DAYS and to_d == latest:
        # Khung chuẩn D7/D30/D90/D365 tới ngày mới nhất: xếp hạng từ
        # hàng tỉnh KPI window (không phụ thuộc views daily trễ);
        # thiếu hàng thì repo trả None -> fallback daily (repo call).
        provinces = await acm_read_repo.top_provinces_kpi_window(
            session, window_days, to_d, limit, province_codes=codes
        )
    if provinces is None:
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
    return out


async def meta(session: AsyncSession, locale: str = "vi") -> dict:
    """Danh sách chiều + nhãn."""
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
    # Meta chỉ liệt kê metric truy vấn trực tiếp được (loại DERIVED_METRICS).
    metrics = [
        {"key": k, "label": await labels_repo.get_label(session, "metric", k, locale), "min_tier": v}
        for k, v in policy.METRIC_MIN_TIER.items()
        if k not in policy.DERIVED_METRICS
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
    }


# --- Culture Points (Wikidata, CC0) ---------------------------------------
# Mở cho guest như views. TRẢ TỌA ĐỘ THÔ — khác quy tắc hexes (không trả
# tọa độ thô): di tích/bảo tàng/đình làng là địa điểm CÔNG KHAI, tọa độ
# của chúng vốn công khai trên Wikidata; hexes là dữ liệu địa điểm kinh
# doanh tổng hợp nên chỉ trả ô H3. Phân biệt này đã ghi trong
# docs/culture-points-wikidata.md.

CULTURE_ATTRIBUTION = "Wikidata, CC0"


def culture_priority_tier(sitelinks: int, unesco: bool) -> str:
    """Mức ưu tiên hiển thị culture: large/medium/small.

    large khi UNESCO (P757) hoặc sitelinks >= ngưỡng cao, medium khi
    sitelinks >= ngưỡng vừa, còn lại small. Ngưỡng là config
    CULTURE_PRIORITY_SITELINKS_* (1 nơi, chốt theo phân bố thật
    2026-12-12 — xem app/core/config.py), đọc lúc gọi để đổi env/
    monkeypatch test có hiệu lực ngay.
    """
    if unesco or sitelinks >= config.CULTURE_PRIORITY_SITELINKS_LARGE:
        return "large"
    if sitelinks >= config.CULTURE_PRIORITY_SITELINKS_MEDIUM:
        return "medium"
    return "small"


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


def _part_condition(codes: list[str], names: list[str], model=CulturePoint):
    """Điều kiện lọc cho 1 chiều (region HOẶC province): khớp theo mã
    ACM hoặc theo tên tỉnh app — dòng sync trước khi ACM có dữ liệu có
    province_code NULL nhưng vẫn khớp theo tên. Cả hai đều rỗng ->
    False (fail-closed: không khớp dòng nào) thay vì bỏ lọc.
    Dùng chung culture_points/transport_points (cùng cột province*)."""
    ors = []
    if codes:
        ors.append(model.province_code.in_(codes))
    if names:
        ors.append(model.province.in_(names))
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
            "Chưa có dữ liệu Culture Points — worker culture sync chưa chạy "
            "lần nào (xem GET /v1/admin/sync/status)."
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
                "sitelinks": r.sitelinks,
                "unesco": r.unesco,
                "priority_tier": culture_priority_tier(r.sitelinks, r.unesco),
            }
            for r in rows
        ],
        "attribution": CULTURE_ATTRIBUTION,
    }
    return result


# --- Transport Points (OpenStreetMap, ODbL) -------------------------------
# Mirror culture_points: mở cho guest, trả tọa độ thô (sân bay/cảng/ga
# là địa điểm công khai, tọa độ vốn công khai trên OSM). Attribution
# ODbL bắt buộc ở mọi response. Xem docs/transport-points-osm.md.

TRANSPORT_ATTRIBUTION = "© OpenStreetMap contributors"


async def transport_points(
    session: AsyncSession,
    region: str | None = None,
    province_code: str | None = None,
    province_name: str | None = None,
    transport_type: str | None = None,
) -> dict:
    """GET /v1/transport-points: điểm giao thông công khai từ OSM.

    region đã normalize (Bac/Trung/Nam); province đã normalize thành
    (mã ACM, tên tỉnh app) — ít nhất 1 trong 2 khi có lọc tỉnh, khớp
    theo mã HOẶC tên như culture. Lọc region hợp mã ACM của miền với
    tên tỉnh app của miền (bảng provinces). Dòng province NULL
    (point-in-polygon không khớp) chỉ khớp khi KHÔNG lọc tỉnh/miền.
    Bảng rỗng (chưa sync lần nào) -> NoDataError 503; lọc ra 0 dòng
    là 200 + total 0. Sắp xếp priority giảm dần (sân bay trước).
    """
    conditions = []
    if transport_type is not None:
        conditions.append(TransportPoint.type == transport_type)
    if region is not None:
        codes = await _region_province_codes(session, region)
        names = await _province_names_for_codes(session, codes or [])
        names = sorted(set(names) | set(await _region_province_names(session, region)))
        conditions.append(_part_condition(codes or [], names, TransportPoint))
    if province_code is not None or province_name is not None:
        codes = [province_code] if province_code else []
        names = [province_name] if province_name else []
        if province_code and not province_name:
            names = await _province_names_for_codes(session, [province_code])
        conditions.append(_part_condition(codes, names, TransportPoint))

    latest = (
        await session.execute(select(func.max(TransportPoint.retrieved_at)))
    ).scalar()
    if latest is None:
        raise NoDataError(
            "Chưa có dữ liệu Transport Points — worker transport sync chưa "
            "chạy lần nào (xem GET /v1/admin/sync/status)."
        )
    as_of = latest.date().isoformat() if hasattr(latest, "date") else str(latest)
    stmt = (
        select(TransportPoint)
        .where(*conditions)
        .order_by(
            TransportPoint.priority.desc(),
            TransportPoint.type,
            TransportPoint.name,
        )
    )
    rows = (await session.execute(stmt)).scalars().all()
    return {
        "asOf": as_of,
        "total": len(rows),
        "points": [
            {
                "source_id": r.source_id,
                "type": r.type,
                "name": r.name,
                "province": r.province,
                "province_code": r.province_code,
                "priority": r.priority,
                "lat": r.lat,
                "lng": r.lng,
                "source_url": r.source_url,
            }
            for r in rows
        ],
        "attribution": TRANSPORT_ATTRIBUTION,
    }
