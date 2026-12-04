"""Tầng truy vấn dữ liệu cho /v1/* (BE 31-35).

- Mọi hàm nhận `identity` đã xác thực; kiểm tra quyền ĐÃ XONG ở router
  (permissions/data.py: check_*) TRƯỚC KHI gọi vào đây — hàm query chỉ áp giới hạn tầng
  (clamp cửa sổ, lọc region) chứ không tự quyết quyền.
- Không endpoint nào trả tọa độ thô hay doanh thu: các hàm này chỉ SELECT
  các cột trong METRIC_COLUMNS + khóa chiều; fact_hex không có lat/lng.
- Chỉ số dẫn xuất (connections_per_venue, growth_pct, share_pct) tính từ
  số cơ sở. "Mỗi phút" = lượt/ngày / 1440 (dẫn xuất, không realtime).
- Truy vấn fact/dim qua repositories (facts_repo/dims_repo/labels) nhận
  Session từ session; không còn SQL thô ở đây (wave 2B).
"""

import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import NoDataError, invalid_param
from ..dependencies.auth import Identity
from ..permissions import policy
from ..repositories import dims_repo, facts_repo
from ..repositories import labels as labels_repo
from . import hexes as hexes_lib

# Re-export để router bắt queries.NoDataError như cũ (class gốc ở core).
__all__ = ["NoDataError"]


async def _latest_date(session: AsyncSession) -> str | None:
    return await facts_repo.latest_fact_date(session)


async def asof(session: AsyncSession) -> dict:
    return await facts_repo.asof_payload(session)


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


def _metric_value(row, metric: str):
    value = row["v"]
    if value is None:
        return 0
    if metric == "connections_per_venue":
        return round(float(value), 2)
    return int(value)


async def snapshot(session: AsyncSession, identity: Identity, days: int, include_views: bool = True) -> dict:
    """Tổng toàn quốc trong cửa sổ + tăng trưởng so với kỳ trước (BE 32).

    `include_views=False` (router đã check_metric "views" thất bại):
    ẩn views + nhãn views — khách vẫn xem connections/venues/partners.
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

    async def _totals(a: str, b: str) -> dict:
        return await facts_repo.national_totals(session, a, b)

    cur = await _totals(start.isoformat(), end.isoformat())
    prev = await _totals(prev_start.isoformat(), prev_end.isoformat())
    cov_val = await facts_repo.provinces_covered_on(session, end.isoformat())
    growth = None
    if prev["connections"]:
        growth = round((cur["connections"] - prev["connections"]) * 100.0 / prev["connections"], 2)
    per_day = round(cur["connections"] / days, 2) if days else 0
    out = {
        "asOf": await asof(session),
        "window_days": days,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "connections": cur["connections"],
        "venues": cur["venues"],
        "partners": cur["partners"],
        "provinces_covered": cov_val,
        "growth_pct": growth,
        "per_day": per_day,
        "per_minute": round(per_day / 1440, 2),
        "labels": {
            "connections": await labels_repo.get_label(session, "metric", "connections"),
            "venues": await labels_repo.get_label(session, "metric", "venues"),
            "partners": await labels_repo.get_label(session, "metric", "partners"),
        },
    }
    if include_views:
        out["views"] = cur["views"]
        out["labels"]["views"] = await labels_repo.get_label(session, "metric", "views")
    if clamped:
        out["clamped"] = True
        out["note"] = f"Cửa sổ cắt về tối đa {max_days} ngày của tầng {identity.tier}."
    return out


async def timeseries(
    session: AsyncSession, identity: Identity, metric: str,
    from_s: str | None, to_s: str | None, region: str | None,
    province: str | None, venue_type: str | None, granularity: str,
) -> dict:
    """Chuỗi theo ngày/tuần/tháng + kỳ trước + chênh lệch % (BE 33)."""
    latest = await _require_data(session)
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    if granularity not in ("day", "week", "month"):
        raise invalid_param("granularity chỉ nhận day|week|month.")
    cur_rows = {
        _period_key(r["period"]): _metric_value(r, metric)
        for r in await facts_repo.timeseries_points(
            session, metric, granularity, from_d, to_d, region, province, venue_type
        )
    }

    # Kỳ trước: cửa sổ cùng độ dài ngay trước from_d. Căn theo THỨ TỰ
    # (điểm thứ i của kỳ này so với điểm thứ i của kỳ trước) vì nhãn
    # thời gian của 2 kỳ khác nhau.
    n_days = (datetime.date.fromisoformat(to_d) - datetime.date.fromisoformat(from_d)).days + 1
    prev_to = datetime.date.fromisoformat(from_d) - datetime.timedelta(days=1)
    prev_from = prev_to - datetime.timedelta(days=n_days - 1)
    prev_rows = {
        _period_key(r["period"]): _metric_value(r, metric)
        for r in await facts_repo.timeseries_points(
            session, metric, granularity,
            prev_from.isoformat(), prev_to.isoformat(), region, province, venue_type,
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
        out["note"] = (
            f"Cửa sổ cắt về tối đa {policy.max_days(identity.tier)} ngày "
            f"của tầng {identity.tier}."
        )
    return out


async def breakdown(
    session: AsyncSession, identity: Identity, metric: str, by: str,
    split_by: str | None, from_s: str | None, to_s: str | None,
    region: str | None, province: str | None, venue_type: str | None,
) -> dict:
    """Breakdown tổng quát: metric x chiều (+ lọc), suy từ fact_daily_metrics.

    Hỗ trợ: partners theo venue_type / province; venue_type lọc theo 1 tỉnh;
    rollup theo miền; ma trận miền x loại địa điểm (split_by).
    Ngành/định dạng: ETL mô phỏng chưa cấp chiều này -> trả rỗng + note
    (khung §5: không bịa số).
    """
    latest = await _require_data(session)
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    if by in ("industry", "format"):
        return {
            "asOf": await asof(session), "metric": metric, "by": by,
            "label": await labels_repo.get_label(session, "metric", metric),
            "from": from_d, "to": to_d, "rows": [], "other": None,
            "note": "Chưa có dữ liệu theo ngành/định dạng từ DWH "
                    "(ETL mô phỏng R2 chưa cấp chiều này).",
        }
    if split_by and (split_by not in facts_repo.BY_COLUMNS or split_by == by):
        raise invalid_param(
            "split_by phải là chiều khác 'by' (venue_type|province|region)."
        )
    raw = []
    for r in await facts_repo.breakdown_rows(
        session, metric, by, split_by, from_d, to_d, region, province, venue_type
    ):
        row = {
            "key": r["k1"],
            "label": await labels_repo.get_label(session, by, r["k1"]),
            "value": _metric_value(r, metric),
            "connections": r["c"] or 0,
            "venues": r["ven"] or 0,
        }
        if split_by:
            row["split_key"] = r["k2"]
            row["split_label"] = await labels_repo.get_label(session, split_by, r["k2"])
        raw.append(row)
    kept, other = hexes_lib.apply_threshold(
        raw, policy.THRESHOLD_MIN_VENUES, policy.THRESHOLD_MIN_CONNECTIONS
    )
    total = sum(r["value"] for r in raw)
    for r in kept:
        r["share_pct"] = round(r["value"] * 100.0 / total, 2) if total else 0
    other_out = None
    if other["grouped"]:
        other_value = total - sum(r["value"] for r in kept)
        other_out = {
            "key": "other", "label": "Khác",
            "value": other_value,
            "connections": other["connections"], "venues": other["venues"],
            "grouped": other["grouped"],
            "share_pct": round(other_value * 100.0 / total, 2) if total else 0,
        }
    out = {
        "asOf": await asof(session),
        "metric": metric,
        "label": await labels_repo.get_label(session, "metric", metric),
        "by": by,
        "split_by": split_by,
        "from": from_d,
        "to": to_d,
        "rows": kept,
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
    """Heatmap (BE 35): Khách -> bong bóng theo tỉnh; Lead -> ô H3 res 7/8.

    Không bao giờ trả tọa độ: ô H3 chỉ có h3_index + số liệu; tỉnh chỉ có
    province code + số liệu.
    """
    latest = await _require_data(session)
    date = clamp_date(identity, latest, date_s)
    if identity.tier == "guest" or res is None:
        rows = await facts_repo.province_bubbles(session, date)
        raw = []
        for r in rows:
            if region:
                reg = await dims_repo.province_region(session, r["province"])
                if not reg or reg != region:
                    continue
            if province and r["province"] != province:
                continue
            raw.append({
                "province": r["province"],
                "label": await labels_repo.get_label(session, "province", r["province"]),
                "connections": r["c"] or 0,
                "venues": r["ven"] or 0,
            })
        kept, other = hexes_lib.apply_threshold(
            raw, policy.THRESHOLD_MIN_VENUES, policy.THRESHOLD_MIN_CONNECTIONS
        )
        total = sum(r["connections"] for r in raw)
        for r in kept:
            r["share_pct"] = round(r["connections"] * 100.0 / total, 2) if total else 0
        return {
            "asOf": await asof(session), "res": "province", "date": date,
            "cells": kept,
            "other": {"connections": other["connections"], "venues": other["venues"],
                      "grouped": other["grouped"]} if other["grouped"] else None,
        }
    # H3: quyền res đã kiểm tra ở router; lọc ở tầng query (khung §0.2).
    provinces = None
    if identity.tier == "lead" and identity.is_lead_region and res == 8:
        provinces = identity.regions
    elif region:
        provinces = await dims_repo.provinces_in_region(session, region)
        if not provinces:
            return {"asOf": await asof(session), "res": res, "date": date, "cells": [], "other": None}
    rows = await facts_repo.hex_cells(session, date, res, provinces=provinces, province=province)
    raw = []
    for r in rows:
        if bbox and not hexes_lib.cell_center_in_bbox(r["h3_index"], bbox):
            continue
        raw.append({
            "h3": r["h3_index"], "province": r["province"],
            "connections": r["connections"] or 0, "venues": r["venues"] or 0,
        })
    kept, other = hexes_lib.apply_threshold(
        raw, policy.THRESHOLD_MIN_VENUES, policy.THRESHOLD_MIN_CONNECTIONS
    )
    return {
        "asOf": await asof(session), "res": res, "date": date, "cells": kept,
        "other": {"connections": other["connections"], "venues": other["venues"],
                  "grouped": other["grouped"]} if other["grouped"] else None,
    }


async def meta(session: AsyncSession, locale: str = "vi") -> dict:
    """Danh sách chiều + nhãn (đọc từ BẢNG, không hardcode trong code)."""
    venue_types = [
        {"code": r[0], "label": await labels_repo.get_label(session, "venue_type", r[0], locale), "count": r[1]}
        for r in await dims_repo.list_venue_types(session)
    ]
    provinces = [
        {
            "code": r[0],
            "label": await labels_repo.get_label(session, "province", r[0], locale),
            "region": r[1],
            "venues": r[2],
        }
        for r in await dims_repo.list_provinces(session)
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
