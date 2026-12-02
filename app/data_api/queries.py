"""Tầng truy vấn dữ liệu cho /v1/* (BE 31-35).

- Mọi hàm nhận `identity` đã xác thực; kiểm tra quyền ĐÃ XONG ở router
  (tiers.check_*) TRƯỚC KHI gọi vào đây — hàm query chỉ áp giới hạn tầng
  (clamp cửa sổ, lọc region) chứ không tự quyết quyền.
- Không endpoint nào trả tọa độ thô hay doanh thu: các hàm này chỉ SELECT
  các cột trong METRIC_COLUMNS + khóa chiều; fact_hex không có lat/lng.
- Chỉ số dẫn xuất (connections_per_venue, growth_pct, share_pct) tính từ
  số cơ sở. "Mỗi phút" = lượt/ngày / 1440 (dẫn xuất, không realtime).
"""

import datetime
import sqlite3

from .. import config
from . import hexes as hexes_lib, labels, policy
from .tiers import Identity

_METRIC_SQL = {
    "connections": "SUM(f.connections)",
    "views": "SUM(f.views)",
    "venues": "SUM(f.venues)",
    "partners": "SUM(f.partners)",
    "connections_per_venue": "SUM(f.connections) * 1.0 / NULLIF(SUM(f.venues), 0)",
}

_BY_SQL = {
    "venue_type": ("venue_type", "f.venue_type"),
    "province": ("province", "f.province"),
    "region": ("region", "p.region"),
}


class NoDataError(Exception):
    """Chưa có dữ liệu tổng hợp — ETL chưa chạy."""


def _latest_date(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT MAX(date) FROM fact_daily_metrics").fetchone()
    return row[0] if row and row[0] else None


def asof(conn: sqlite3.Connection) -> dict:
    """asOf: ngày dữ liệu mới nhất + thời điểm ETL xong (không dùng "Realtime").

    updated_at = lần ETL ghi dữ liệu xong gần nhất (ok hoặc reconcile_failed
    — dữ liệu đã ghi trong cả hai trường hợp); status cho biết đối soát.
    """
    latest = _latest_date(conn)
    row = conn.execute(
        "SELECT finished_at, status FROM etl_runs "
        "WHERE status IN ('ok', 'reconcile_failed') ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return {"date": latest, "updated_at": row[0] if row else None,
            "status": row[1] if row else None}


def _require_data(conn: sqlite3.Connection) -> str:
    latest = _latest_date(conn)
    if latest is None:
        raise NoDataError(
            "Chưa có dữ liệu tổng hợp — chạy ETL: python scripts/run_etl.py"
        )
    return latest


def _parse_date(value: str | None) -> datetime.date | None:
    if not value:
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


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
    if to_d > latest_d:
        to_d = latest_d
    if from_d is None:
        from_d = to_d - datetime.timedelta(days=default_days - 1)
    if from_d > to_d:
        from_d = to_d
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

    date_s sai định dạng -> ValueError (router trả 400).
    """
    latest_d = datetime.date.fromisoformat(latest)
    if not date_s:
        return latest
    d = _parse_date(date_s)
    if d is None:
        raise ValueError("date phải dạng YYYY-MM-DD.")
    min_d = latest_d - datetime.timedelta(days=policy.max_days(identity.tier) - 1)
    return min(max(d, min_d), latest_d).isoformat()


def _metric_value(row: sqlite3.Row, metric: str):
    value = row["v"]
    if value is None:
        return 0
    if metric == "connections_per_venue":
        return round(float(value), 2)
    return int(value)


def snapshot(conn: sqlite3.Connection, identity: Identity, days: int) -> dict:
    """Tổng toàn quốc trong cửa sổ + tăng trưởng so với kỳ trước (BE 32)."""
    latest = _require_data(conn)
    max_days = policy.max_days(identity.tier)
    clamped = False
    if days > max_days:
        days = max_days
        clamped = True
    if days < 1:
        days = 1
    end = datetime.date.fromisoformat(latest)
    start = end - datetime.timedelta(days=days - 1)
    prev_end = start - datetime.timedelta(days=1)
    prev_start = prev_end - datetime.timedelta(days=days - 1)

    def _totals(a: str, b: str) -> dict:
        row = conn.execute(
            "SELECT COALESCE(SUM(connections),0) c, COALESCE(SUM(views),0) v, "
            "COALESCE(SUM(venues),0) ven, COALESCE(SUM(partners),0) p "
            "FROM agg_national_daily WHERE date BETWEEN ? AND ?",
            (a, b),
        ).fetchone()
        return {"connections": row["c"], "views": row["v"],
                "venues": row["ven"], "partners": row["p"]}

    cur = _totals(start.isoformat(), end.isoformat())
    prev = _totals(prev_start.isoformat(), prev_end.isoformat())
    cov = conn.execute(
        "SELECT provinces_covered FROM agg_national_daily WHERE date = ?",
        (end.isoformat(),),
    ).fetchone()
    growth = None
    if prev["connections"]:
        growth = round((cur["connections"] - prev["connections"]) * 100.0 / prev["connections"], 2)
    per_day = round(cur["connections"] / days, 2) if days else 0
    out = {
        "asOf": asof(conn),
        "window_days": days,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "connections": cur["connections"],
        "views": cur["views"],
        "venues": cur["venues"],
        "partners": cur["partners"],
        "provinces_covered": cov[0] if cov else 0,
        "growth_pct": growth,
        "per_day": per_day,
        "per_minute": round(per_day / 1440, 2),  # dẫn xuất từ số ngày (mockup "Mỗi phút")
        "labels": {
            "connections": labels.label(conn, "metric", "connections"),
            "views": labels.label(conn, "metric", "views"),
            "venues": labels.label(conn, "metric", "venues"),
            "partners": labels.label(conn, "metric", "partners"),
        },
    }
    if clamped:
        out["clamped"] = True
        out["note"] = f"Cửa sổ cắt về tối đa {max_days} ngày của tầng {identity.tier}."
    return out


def timeseries(
    conn: sqlite3.Connection, identity: Identity, metric: str,
    from_s: str | None, to_s: str | None, region: str | None,
    province: str | None, venue_type: str | None, granularity: str,
) -> dict:
    """Chuỗi theo ngày/tuần/tháng + kỳ trước + chênh lệch % (BE 33)."""
    latest = _require_data(conn)
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    if granularity == "day":
        bucket = "f.date"
    elif granularity == "week":
        bucket = "date(f.date, 'weekday 0', '-6 days')"
    elif granularity == "month":
        bucket = "substr(f.date, 1, 7)"
    else:
        raise ValueError("granularity chỉ nhận day|week|month.")
    where = ["f.date BETWEEN ? AND ?"]
    params: list = [from_d, to_d]
    if region:
        where.append("p.region = ?")
        params.append(region)
    if province:
        where.append("f.province = ?")
        params.append(province)
    if venue_type:
        where.append("f.venue_type = ?")
        params.append(venue_type)
    sql = (
        f"SELECT {bucket} AS period, {_METRIC_SQL[metric]} AS v "
        "FROM fact_daily_metrics f "
        "LEFT JOIN provinces p ON p.province = f.province "
        f"WHERE {' AND '.join(where)} GROUP BY period ORDER BY period"
    )
    cur_rows = {r["period"]: _metric_value(r, metric) for r in conn.execute(sql, params).fetchall()}

    # Kỳ trước: cửa sổ cùng độ dài ngay trước from_d. Căn theo THỨ TỰ
    # (điểm thứ i của kỳ này so với điểm thứ i của kỳ trước) vì nhãn
    # thời gian của 2 kỳ khác nhau.
    n_days = (datetime.date.fromisoformat(to_d) - datetime.date.fromisoformat(from_d)).days + 1
    prev_to = datetime.date.fromisoformat(from_d) - datetime.timedelta(days=1)
    prev_from = prev_to - datetime.timedelta(days=n_days - 1)
    prev_params = [prev_from.isoformat(), prev_to.isoformat()] + params[2:]
    prev_rows = {r["period"]: _metric_value(r, metric) for r in conn.execute(sql, prev_params).fetchall()}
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
        "asOf": asof(conn),
        "metric": metric,
        "label": labels.label(conn, "metric", metric),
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


def breakdown(
    conn: sqlite3.Connection, identity: Identity, metric: str, by: str,
    split_by: str | None, from_s: str | None, to_s: str | None,
    region: str | None, province: str | None, venue_type: str | None,
) -> dict:
    """Breakdown tổng quát: metric x chiều (+ lọc), suy từ fact_daily_metrics.

    Hỗ trợ: partners theo venue_type / province; venue_type lọc theo 1 tỉnh;
    rollup theo miền; ma trận miền x loại địa điểm (split_by).
    Ngành/định dạng: ETL mô phỏng chưa cấp chiều này -> trả rỗng + note
    (khung §5: không bịa số).
    """
    latest = _require_data(conn)
    from_d, to_d, clamped = clamp_window(identity, latest, from_s, to_s, 30)
    if by in ("industry", "format"):
        return {
            "asOf": asof(conn), "metric": metric, "by": by,
            "label": labels.label(conn, "metric", metric),
            "from": from_d, "to": to_d, "rows": [], "other": None,
            "note": "Chưa có dữ liệu theo ngành/định dạng từ DWH "
                    "(ETL mô phỏng R2 chưa cấp chiều này).",
        }
    by_key, by_col = _BY_SQL[by]
    split_col = None
    if split_by:
        if split_by not in _BY_SQL or split_by == by:
            raise ValueError("split_by phải là chiều khác 'by' (venue_type|province|region).")
        split_col = _BY_SQL[split_by][1]
    select_cols = f"{by_col} AS k1"
    group_cols = "k1"
    if split_col:
        select_cols += f", {split_col} AS k2"
        group_cols += ", k2"
    where = ["f.date BETWEEN ? AND ?"]
    params: list = [from_d, to_d]
    if region:
        where.append("p.region = ?")
        params.append(region)
    if province:
        where.append("f.province = ?")
        params.append(province)
    if venue_type:
        where.append("f.venue_type = ?")
        params.append(venue_type)
    sql = (
        f"SELECT {select_cols}, {_METRIC_SQL[metric]} AS v, "
        "SUM(f.connections) AS c, SUM(f.venues) AS ven "
        "FROM fact_daily_metrics f "
        "LEFT JOIN provinces p ON p.province = f.province "
        f"WHERE {' AND '.join(where)} GROUP BY {group_cols} ORDER BY v DESC"
    )
    raw = []
    for r in conn.execute(sql, params).fetchall():
        row = {
            "key": r["k1"],
            "label": labels.label(conn, by, r["k1"]),
            "value": _metric_value(r, metric),
            "connections": r["c"] or 0,
            "venues": r["ven"] or 0,
        }
        if split_col:
            row["split_key"] = r["k2"]
            row["split_label"] = labels.label(conn, split_by, r["k2"])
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
        "asOf": asof(conn),
        "metric": metric,
        "label": labels.label(conn, "metric", metric),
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


def hexes(
    conn: sqlite3.Connection, identity: Identity, res: int | None,
    bbox: tuple[float, float, float, float] | None, province: str | None,
    region: str | None, date_s: str | None,
) -> dict:
    """Heatmap (BE 35): Khách -> bong bóng theo tỉnh; Lead -> ô H3 res 7/8.

    Không bao giờ trả tọa độ: ô H3 chỉ có h3_index + số liệu; tỉnh chỉ có
    province code + số liệu.
    """
    latest = _require_data(conn)
    date = clamp_date(identity, latest, date_s)
    if identity.tier == "guest" or res is None:
        # Bong bóng theo tỉnh (ngày mới nhất của cửa sổ hoặc ?date=).
        rows = conn.execute(
            "SELECT province, SUM(connections) c, SUM(venues) ven "
            "FROM fact_daily_metrics WHERE date = ? GROUP BY province ORDER BY c DESC",
            (date,),
        ).fetchall()
        raw = []
        for r in rows:
            if region:
                reg = conn.execute(
                    "SELECT region FROM provinces WHERE province = ?", (r["province"],)
                ).fetchone()
                if not reg or reg[0] != region:
                    continue
            if province and r["province"] != province:
                continue
            raw.append({
                "province": r["province"],
                "label": labels.label(conn, "province", r["province"]),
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
            "asOf": asof(conn), "res": "province", "date": date,
            "cells": kept,
            "other": {"connections": other["connections"], "venues": other["venues"],
                      "grouped": other["grouped"]} if other["grouped"] else None,
        }
    # H3: quyền res đã kiểm tra ở router; lọc ở tầng query (khung §0.2).
    where = ["date = ?", "res = ?"]
    params: list = [date, res]
    if identity.tier == "lead" and identity.is_lead_region and res == 8:
        placeholders = ",".join("?" for _ in identity.regions)
        where.append(f"province IN ({placeholders})")
        params.extend(identity.regions)
    elif region:
        provinces = [r[0] for r in conn.execute(
            "SELECT province FROM provinces WHERE region = ?", (region,)).fetchall()]
        if not provinces:
            return {"asOf": asof(conn), "res": res, "date": date, "cells": [], "other": None}
        placeholders = ",".join("?" for _ in provinces)
        where.append(f"province IN ({placeholders})")
        params.extend(provinces)
    if province:
        where.append("province = ?")
        params.append(province)
    rows = conn.execute(
        "SELECT h3_index, province, connections, venues FROM fact_hex "
        f"WHERE {' AND '.join(where)} ORDER BY connections DESC",
        params,
    ).fetchall()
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
        "asOf": asof(conn), "res": res, "date": date, "cells": kept,
        "other": {"connections": other["connections"], "venues": other["venues"],
                  "grouped": other["grouped"]} if other["grouped"] else None,
    }


def meta(conn: sqlite3.Connection, locale: str = "vi") -> dict:
    """Danh sách chiều + nhãn (đọc từ BẢNG, không hardcode trong code)."""
    venue_types = [
        {"code": r[0], "label": labels.label(conn, "venue_type", r[0], locale),
         "count": r[1]}
        for r in conn.execute("SELECT type, count FROM venue_types ORDER BY count DESC").fetchall()
    ]
    provinces = [
        {"code": r[0], "label": labels.label(conn, "province", r[0], locale),
         "region": r[1], "venues": r[2]}
        for r in conn.execute(
            "SELECT province, region, venues FROM provinces ORDER BY venues DESC"
        ).fetchall()
    ]
    industries = [
        {"code": r[0], "label": r[0]}
        for r in conn.execute("SELECT industry FROM industry_stats ORDER BY industry").fetchall()
    ]
    formats = [
        {"code": r[0], "label": r[0]}
        for r in conn.execute("SELECT name FROM ad_formats ORDER BY name").fetchall()
    ]
    metrics = [
        {"key": k, "label": labels.label(conn, "metric", k, locale), "min_tier": v}
        for k, v in policy.METRIC_MIN_TIER.items()
    ]
    return {
        "asOf": asof(conn),
        "metrics": metrics,
        "dimensions": {
            "venue_types": venue_types,
            "provinces": provinces,
            "regions": labels.labels_for_dim(conn, "region", locale),
            "industries": industries,
            "formats": formats,
        },
        "thresholds": {
            "min_venues": policy.THRESHOLD_MIN_VENUES,
            "min_connections": policy.THRESHOLD_MIN_CONNECTIONS,
        },
        "matrix_note": "Ma trận mở khoá §6.3 là bản đề xuất, chờ duyệt (D-R2-01).",
    }
