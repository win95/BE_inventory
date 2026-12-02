"""ETL mô phỏng cho Data API (BE 27-30, Docs §8.1/§6.4).

MÔ PHỎNG (tran chốt D-R2-03, 2026-11-30 — không chờ DWH thật): số liệu
tổng hợp từ bảng SQLite hiện có (network_stats, provinces, venue_types).
Mọi số đều xác định (deterministic): chạy lại cùng ngày ra cùng số —
đối soát (BE 30) mới có ý nghĩa.

Công thức mô phỏng (ghi rõ để DWH thật thay vào):
- Tổng lượt/ngày = network_stats.connections / 30 (coi connections là
  tổng 30 ngày — khớp "25,4M lượt/30 ngày" của dữ liệu mẫu cũ).
- Tỉnh chia theo tỉ trọng venues (provinces.venues / tổng venues);
  tỉnh venues = 0 thì không có hoạt động (connections = 0).
- Loại địa điểm chia theo tỉ trọng count (venue_types.count / tổng).
- Hệ số ngày trong tuần: T7 +35%, CN +25% so với ngày thường
  (theo Figma: "thứ Bảy cao hơn ngày thường 35%").
- Nhiễu xác định ±10% từ hash(date|tỉnh|loại) — không random theo lần chạy.
- views = connections x 0,55 (tỉ lệ mô phỏng, hash ±10%).
- partners: chains (195) chia theo tỉ trọng tỉnh x loại.
- venues_active: venues tỉnh x tỉ trọng loại (làm tròn).
- Chỉ tạo ngày ĐÃ QUA (complete days): cửa sổ [run_date - history, run_date - 1].
- H3 (BE 28): centroid tỉnh -> ô res 7 trung tâm + vòng 1, res 8 = ô con;
  chỉ giữ ETL_HEX_HISTORY_DAYS ngày gần nhất (bản đồ là trạng thái hiện tại).

Đầu nối DWH thật (điểm thay sau): thay thân hàm `_load_source` + công thức
trong `_simulate_day` bằng đọc view/bảng DWH, giữ nguyên tên bảng đích
(fact_daily_metrics, agg_national_daily, fact_hex) và chữ ký run_etl —
API không đổi.
"""

import asyncio
import datetime
import json
import logging
import sqlite3

try:
    from zoneinfo import ZoneInfo
except ImportError:  # noqa: BLE001 - Python < 3.9
    ZoneInfo = None  # type: ignore[assignment]

from .. import config, db
from . import cache, hexes, labels
from .schema_indexes import ensure_data_api_indexes

logger = logging.getLogger("awing.data_api.etl")

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh") if ZoneInfo is not None else datetime.timezone(
    datetime.timedelta(hours=7)
)
VIEW_RATIO = 0.55  # views / connections (mô phỏng — xem docstring module)
WEEKEND_FACTORS = {5: 1.35, 6: 1.25}  # T7 +35%, CN +25% (Figma)


def today_vn() -> datetime.date:
    return datetime.datetime.now(VN_TZ).date()


def _load_source(conn: sqlite3.Connection) -> dict:
    """Đọc bảng nguồn hiện có. Thiếu dữ liệu -> lỗi rõ ràng (không bịa số)."""
    # Tên tỉnh cũ (63 tỉnh) -> 34 tỉnh mới trước khi sinh fact/hex: tỉnh cũ
    # không có centroid nên không sinh ô H3 -> đối soát hex7 lệch.
    labels.normalize_provinces(conn)
    conn.commit()
    stats = conn.execute("SELECT * FROM network_stats WHERE id = 1").fetchone()
    if stats is None or stats["connections"] is None:
        raise RuntimeError(
            "Thiếu network_stats — nhập dữ liệu mẫu trước: "
            "python scripts/import_csv.py"
        )
    provinces = conn.execute(
        "SELECT province, venues, region FROM provinces ORDER BY province"
    ).fetchall()
    if not provinces:
        raise RuntimeError("Bảng provinces rỗng — chạy scripts/import_csv.py trước.")
    types = conn.execute("SELECT type, count FROM venue_types ORDER BY type").fetchall()
    if not types:
        raise RuntimeError("Bảng venue_types rỗng — chạy scripts/import_csv.py trước.")
    total_venues = sum(p["venues"] or 0 for p in provinces)
    total_types = sum(t["count"] or 0 for t in types)
    if total_venues <= 0 or total_types <= 0:
        raise RuntimeError("Tổng venues/type = 0 — dữ liệu nguồn chưa nhập đúng.")
    return {
        "connections_30d": int(stats["connections"]),
        "chains": int(stats["chains"] or 0),
        "provinces": [(p["province"], int(p["venues"] or 0)) for p in provinces],
        "types": [(t["type"], int(t["count"] or 0)) for t in types],
        "total_venues": total_venues,
        "total_types": total_types,
    }


def _simulate_day(source: dict, day: datetime.date):
    """Sinh fact cho 1 ngày. Trả (fact_rows, national_totals)."""
    total_daily = source["connections_30d"] / 30.0
    dow_factor = WEEKEND_FACTORS.get(day.weekday(), 1.0)
    rows = []
    totals = {"connections": 0, "views": 0, "venues": 0, "partners": 0}
    provinces_covered = 0
    for prov, venues_p in source["provinces"]:
        prov_share = venues_p / source["total_venues"] if venues_p else 0.0
        if venues_p > 0:
            provinces_covered += 1
        for type_name, type_count in source["types"]:
            type_share = type_count / source["total_types"]
            if prov_share == 0:
                connections = views = venues = partners = 0
            else:
                noise = 0.9 + 0.2 * hexes.hash01(day.isoformat(), prov, type_name)
                connections = round(total_daily * prov_share * type_share * dow_factor * noise)
                views = round(
                    connections * VIEW_RATIO
                    * (0.9 + 0.2 * hexes.hash01("v", day.isoformat(), prov, type_name))
                )
                venues = round(venues_p * type_share)
                partners = round(source["chains"] * prov_share * type_share)
            rows.append((day.isoformat(), prov, type_name, connections, views, venues, partners))
            totals["connections"] += connections
            totals["views"] += views
            totals["venues"] += venues
            totals["partners"] += partners
    return rows, totals, provinces_covered


def _simulate_hex(source: dict, day: datetime.date, facts_by_province: dict) -> list:
    """Sinh fact_hex cho 1 ngày: mỗi tỉnh có venues>0 -> ô res 7 + res 8."""
    rows = []
    for prov, venues_p in source["provinces"]:
        if venues_p <= 0:
            continue
        conn_prov, ven_prov = facts_by_province.get(prov, (0, 0))
        if conn_prov <= 0 and ven_prov <= 0:
            continue
        for res in (7, 8):
            cells = hexes.cells_for_province(prov, res)
            if not cells:
                continue
            weights = [w for _, w in cells]
            conns = hexes.split_value(conn_prov, weights)
            vens = hexes.split_value(ven_prov, weights)
            for (cell, _w), c, v in zip(cells, conns, vens):
                rows.append((day.isoformat(), res, cell, prov, c, v))
    return rows


def run_etl(
    conn: sqlite3.Connection,
    run_date: datetime.date | None = None,
    history_days: int | None = None,
) -> dict:
    """Chạy ETL mô phỏng cho cửa sổ lịch sử (idempotent — chạy lại an toàn).

    Trả dict kết quả; ghi etl_runs + đối soát; xóa cache API khi xong.
    Lỗi -> status 'failed', raise lại để kẻ gọi (scheduler/CLI) thấy.
    """
    ensure_data_api_indexes(conn)
    run_date = run_date or today_vn()
    history_days = history_days if history_days is not None else config.ETL_HISTORY_DAYS
    hex_days = min(config.ETL_HEX_HISTORY_DAYS, history_days)
    started = datetime.datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    cur = conn.execute(
        "INSERT INTO etl_runs (run_date, started_at, status) VALUES (?, ?, 'running')",
        (run_date.isoformat(), started),
    )
    run_id = cur.lastrowid
    conn.commit()
    try:
        source = _load_source(conn)
        end = run_date - datetime.timedelta(days=1)  # chỉ ngày đã qua
        start = end - datetime.timedelta(days=history_days - 1)
        hex_start = end - datetime.timedelta(days=hex_days - 1)
        n_facts = 0
        n_hex = 0
        day = start
        while day <= end:
            fact_rows, totals, covered = _simulate_day(source, day)
            conn.execute(
                "DELETE FROM fact_daily_metrics WHERE date = ?", (day.isoformat(),)
            )
            conn.executemany(
                "INSERT INTO fact_daily_metrics "
                "(date, province, venue_type, connections, views, venues, partners) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(d, p, t, c, v, ven, par) for (d, p, t, c, v, ven, par) in fact_rows],
            )
            conn.execute(
                "INSERT OR REPLACE INTO agg_national_daily "
                "(date, connections, views, venues, partners, provinces_covered) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (day.isoformat(), totals["connections"], totals["views"],
                 totals["venues"], totals["partners"], covered),
            )
            n_facts += len(fact_rows)
            if day >= hex_start:
                by_prov: dict[str, tuple[int, int]] = {}
                for (_, p, _, c, _, ven, _) in fact_rows:
                    pc, pv = by_prov.get(p, (0, 0))
                    by_prov[p] = (pc + c, pv + ven)
                hex_rows = _simulate_hex(source, day, by_prov)
                conn.execute(
                    "DELETE FROM fact_hex WHERE date = ?", (day.isoformat(),)
                )
                conn.executemany(
                    "INSERT INTO fact_hex (date, res, h3_index, province, connections, venues) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    hex_rows,
                )
                n_hex += len(hex_rows)
            day += datetime.timedelta(days=1)
        conn.commit()
        result = reconcile(conn)
        status = "ok" if result["ok"] else "reconcile_failed"
        finished = datetime.datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE etl_runs SET finished_at = ?, status = ?, rows_facts = ?, "
            "rows_hex = ?, reconcile_json = ? WHERE id = ?",
            (finished, status, n_facts, n_hex, json.dumps(result, ensure_ascii=False), run_id),
        )
        conn.commit()
        if status != "ok":
            logger.warning(
                "[DATA_API_ALERT] ETL %s xong nhưng đối soát LỆCH: %s",
                run_date.isoformat(), json.dumps(result, ensure_ascii=False),
            )
        else:
            logger.info(
                "[DATA_API_ETL] xong %s: %s fact rows, %s hex rows, %s ngày",
                run_date.isoformat(), n_facts, n_hex, history_days,
            )
        cleared = cache.clear()
        logger.info("[DATA_API_ETL] đã xóa %s mục cache /v1 sau ETL.", cleared)
        return {"run_id": run_id, "status": status, "rows_facts": n_facts,
                "rows_hex": n_hex, "reconcile": result}
    except Exception as exc:  # noqa: BLE001 - ghi lỗi vào etl_runs rồi raise
        conn.execute(
            "UPDATE etl_runs SET finished_at = ?, status = 'failed', error = ? WHERE id = ?",
            (datetime.datetime.now(VN_TZ).strftime("%Y-%m-%d %H:%M:%S"), str(exc), run_id),
        )
        conn.commit()
        logger.exception("[DATA_API_ALERT] ETL %s LỖI: %s", run_date.isoformat(), exc)
        raise


def reconcile(conn: sqlite3.Connection) -> dict:
    """Đối soát nội bộ (BE 30): số API vs bảng nguồn (chưa có DWH thật nên
    chỉ đối soát nội bộ — ghi chú rõ trong từng check)."""
    checks = []

    def _check(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})
        if not ok:
            logger.warning("[DATA_API_RECONCILE] LỆCH %s: %s", name, detail)

    dates = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM fact_daily_metrics ORDER BY date").fetchall()]
    if not dates:
        return {"ok": False, "checks": [{"name": "has_data", "ok": False,
                                          "detail": "fact_daily_metrics rỗng"}]}
    n_prov = conn.execute("SELECT COUNT(*) FROM provinces").fetchone()[0]
    n_types = conn.execute("SELECT COUNT(*) FROM venue_types").fetchone()[0]
    n_rows = conn.execute("SELECT COUNT(*) FROM fact_daily_metrics").fetchone()[0]
    _check("fact_row_count", n_rows == len(dates) * n_prov * n_types,
           f"rows={n_rows}, kỳ vọng {len(dates)} ngày x {n_prov} tỉnh x {n_types} loại "
           f"= {len(dates) * n_prov * n_types}")
    stats = conn.execute("SELECT * FROM network_stats WHERE id = 1").fetchone()
    latest = dates[-1]
    daily = conn.execute(
        "SELECT COALESCE(SUM(connections),0) FROM fact_daily_metrics WHERE date = ?",
        (latest,),
    ).fetchone()[0]
    expected_daily = (stats["connections"] or 0) / 30.0 if stats else 0
    ratio = daily / expected_daily if expected_daily else 0
    _check("daily_connections_vs_source", 0.75 <= ratio <= 1.35,
           f"ngày {latest}: SUM={daily}, kỳ vọng ~{expected_daily:.0f} "
           f"(connections/30), tỉ lệ {ratio:.2f} (cho phép 0.75-1.35 do hệ số T7/CN)")
    venues_sum = conn.execute(
        "SELECT COALESCE(SUM(venues),0) FROM fact_daily_metrics WHERE date = ?",
        (latest,),
    ).fetchone()[0]
    src_venues = conn.execute("SELECT COALESCE(SUM(venues),0) FROM provinces").fetchone()[0]
    _check("venues_vs_source", abs(venues_sum - src_venues) <= max(2, src_venues * 0.02),
           f"ngày {latest}: SUM venues fact={venues_sum}, nguồn provinces={src_venues}")
    agg = conn.execute(
        "SELECT connections, views, venues, partners FROM agg_national_daily WHERE date = ?",
        (latest,),
    ).fetchone()
    fact = conn.execute(
        "SELECT COALESCE(SUM(connections),0), COALESCE(SUM(views),0), "
        "COALESCE(SUM(venues),0), COALESCE(SUM(partners),0) "
        "FROM fact_daily_metrics WHERE date = ?",
        (latest,),
    ).fetchone()
    _check("agg_equals_fact_sum", agg is not None and tuple(agg) == tuple(fact),
           f"ngày {latest}: agg={tuple(agg) if agg else None}, fact={tuple(fact)}")
    bad = conn.execute(
        "SELECT COUNT(*) FROM fact_daily_metrics WHERE connections < 0 OR views < 0 "
        "OR venues < 0 OR partners < 0 OR connections IS NULL OR views IS NULL"
    ).fetchone()[0]
    _check("no_negative_or_null", bad == 0, f"dòng âm/NULL: {bad}")
    hex_sum = conn.execute(
        "SELECT COALESCE(SUM(connections),0) FROM fact_hex WHERE date = ? AND res = 7",
        (latest,),
    ).fetchone()[0]
    fact_sum = conn.execute(
        "SELECT COALESCE(SUM(connections),0) FROM fact_daily_metrics WHERE date = ?",
        (latest,),
    ).fetchone()[0]
    _check("hex7_equals_fact_sum",
           abs(hex_sum - fact_sum) <= max(2, fact_sum * 0.02),
           f"ngày {latest}: hex res7 SUM={hex_sum}, fact SUM={fact_sum}")
    return {"ok": all(c["ok"] for c in checks), "checks": checks}


def etl_status(conn: sqlite3.Connection) -> dict:
    """Trạng thái ETL gần nhất + đối soát (cho GET /v1/etl/status)."""
    runs = conn.execute(
        "SELECT id, run_date, started_at, finished_at, status, rows_facts, "
        "rows_hex, reconcile_json, error FROM etl_runs ORDER BY id DESC LIMIT 5"
    ).fetchall()
    out = []
    for r in runs:
        item = dict(r)
        if item.get("reconcile_json"):
            try:
                item["reconcile"] = json.loads(item["reconcile_json"])
            except ValueError:
                item["reconcile"] = None
        item.pop("reconcile_json", None)
        out.append(item)
    latest = conn.execute("SELECT MAX(date) FROM fact_daily_metrics").fetchone()[0]
    return {"latest_fact_date": latest, "runs": out}


class EtlScheduler:
    """Scheduler ETL trong tiến trình (BE 29 — cùng mẫu CrmWorker).

    Kiểm tra mỗi 60 giây: tới ETL_RUN_HOUR mà hôm nay chưa có lần chạy
    thành công thì chạy; tới ETL_ALERT_HOUR mà vẫn chưa xong thì ghi
    cảnh báo [DATA_API_ALERT] (1 lần/ngày).
    """

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False
        self._alerted_date: str | None = None

    async def _loop(self) -> None:
        while self._running:
            try:
                self._tick()
            except Exception:  # noqa: BLE001 - kỳ lỗi thì bỏ qua, kỳ sau bù
                logger.exception("ETL scheduler: kỳ kiểm tra lỗi")
            await asyncio.sleep(60)

    def _tick(self) -> None:
        now = datetime.datetime.now(VN_TZ)
        today = now.date().isoformat()
        conn = db.connect()
        try:
            ok_today = conn.execute(
                "SELECT COUNT(*) FROM etl_runs WHERE run_date = ? AND status = 'ok'",
                (today,),
            ).fetchone()[0]
            if ok_today:
                return
            # Tới giờ cảnh báo mà vẫn chưa xong -> ghi [DATA_API_ALERT] 1 lần/ngày.
            if now.hour >= config.ETL_ALERT_HOUR and self._alerted_date != today:
                logger.warning(
                    "[DATA_API_ALERT] ETL ngày %s chưa xong trước %02d:00 — "
                    "xem etl_runs / GET /v1/etl/status.",
                    today, config.ETL_ALERT_HOUR,
                )
                self._alerted_date = today
            if now.hour < config.ETL_RUN_HOUR:
                return
            # Chạy 1 lần/ngày; lỗi thì retry tối đa 3 lần, cách nhau >= 30 phút.
            last = conn.execute(
                "SELECT started_at, status FROM etl_runs WHERE run_date = ? "
                "ORDER BY id DESC LIMIT 1",
                (today,),
            ).fetchone()
            attempts = conn.execute(
                "SELECT COUNT(*) FROM etl_runs WHERE run_date = ? AND status != 'running'",
                (today,),
            ).fetchone()[0]
            if last is not None:
                if last["status"] == "running":
                    return
                if attempts >= 3:
                    return
                try:
                    last_at = datetime.datetime.strptime(
                        last["started_at"], "%Y-%m-%d %H:%M:%S"
                    ).replace(tzinfo=VN_TZ)
                    if (now - last_at).total_seconds() < 1800:
                        return
                except ValueError:
                    pass
            logger.info("[DATA_API_ETL] tới giờ chạy ETL ngày %s.", today)
            run_etl(conn)
        finally:
            conn.close()

    def start(self) -> None:
        if self._task is not None:
            return
        conn = db.connect()
        try:
            ensure_data_api_indexes(conn)
        finally:
            conn.close()
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


etl_scheduler = EtlScheduler()
