"""Đồng bộ ACM -> App DB (Phase 1.5, D-SYNC-01..05)."""

from __future__ import annotations

import asyncio
import datetime
import logging
from collections.abc import Awaitable, Callable

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .. import db
from ..core import config
from ..data_api.vn_tz import VN_TZ
from ..models import (
    AcmCategoryDaily,
    AcmKpiWindow,
    AcmMienDaily,
    AcmPlacesCategoryMien,
    AcmProvinceCategoryDaily,
    AcmProvinceDaily,
    AcmSyncRun,
    AcmTimeseriesDaily,
    AcmTopPartnersWindow,
)
from ..repositories import acm_functions as acm_fn

logger = logging.getLogger("awing.acm_sync")

# Khóa chống 2 worker/replica sync đồng thời (giữ theo session trên app DB).
ADVISORY_LOCK_KEY = 20261204
# Lần đầu chạy 60s sau khi BE khởi động (D-SYNC-01): API phục vụ trước.
_FIRST_RUN_DELAY_SECONDS = 60


def _blank(value: str | None) -> str:
    """NULL phía function -> '' (khóa chính không chứa NULL; API map ''"""
    return value if value is not None else ""


async def _upsert(
    session: AsyncSession, model, rows: list[dict], pk_cols: tuple[str, ...]
) -> int:
    """Upsert 1 lô vào bảng app DB, 1 transaction riêng (commit ở đây)."""
    if not rows:
        return 0
    stmt = pg_insert(model).values(rows)
    update = {
        col.name: getattr(stmt.excluded, col.name)
        for col in model.__table__.columns
        if col.name not in pk_cols and col.name != "synced_at"
    }
    update["synced_at"] = func.current_timestamp()
    await session.execute(
        stmt.on_conflict_do_update(index_elements=list(pk_cols), set_=update)
    )
    await session.commit()
    return len(rows)


def _kpi_window_rows(row, window: int, as_of: datetime.date, province_code: str) -> list[dict]:
    """1 dòng fn_network_kpi -> hàng acm_kpi_window ('' = toàn quốc)."""
    if row is None:
        return []
    return [
        {
            "window_days": window,
            "as_of": as_of,
            "province_code": province_code,
            "views": row.views,
            "views_prev": row.views_prev,
            "views_change_pct": row.views_change_pct,
            "avg_views_per_day": row.avg_views_per_day,
            "views_per_minute": row.views_per_minute,
            "places": row.places,
            "places_prev": row.places_prev,
            "partners": row.partners,
            "partners_prev": row.partners_prev,
            "provinces": row.provinces,
            "provinces_total": row.provinces_total,
        }
    ]


async def _invalidate_data_cache() -> None:
    """Xoá cache /v1 sau khi sync đã ghi dòng (mọi đường: worker, lần chạy"""
    try:
        from ..data_api import cache

        n = await cache.clear()
        logger.info("ACM sync: đã xoá cache /v1 (%d mục)", n)
    except Exception:
        logger.warning(
            "ACM sync: xoá cache /v1 lỗi (dữ liệu sẽ tươi lại khi hết TTL)",
            exc_info=True,
        )


async def run_sync_once(
    days: int | None = None, windows: tuple[int, ...] | None = None
) -> dict:
    """Chạy 1 lần đồng bộ ACM -> App DB."""
    n_days = config.ACM_SYNC_DAYS if days is None else max(1, days)
    win_days = config.ACM_SYNC_WINDOWS if windows is None else tuple(windows)
    if db.acm_is_fallback():
        # Fallback = ACMBASE chưa set, hoặc trùng DATABASE_URL (gộp DB).
        # Probe thật: chỉ skip khi không thấy function reporting.*.
        functions_available = await db.acm_functions_available()
        if functions_available is True:
            logger.info(
                "ACM sync: gộp DB (DATABASE_URL = ACMBASE_URL) — schema "
                "reporting có function, sync bình thường."
            )
        else:
            if not db.acm_url_configured():
                reason = "ACMBASE_URL chưa set"
            elif functions_available is None:
                reason = "không kiểm tra được function reporting.* (lỗi kết nối DB?)"
            else:
                reason = (
                    "DATABASE_URL = ACMBASE_URL nhưng không thấy function "
                    "reporting.* trên DB này (hoặc user BE không có quyền EXECUTE)"
                )
            logger.info("ACM sync bỏ qua: %s.", reason)
            return {
                "status": "skipped",
                "functions_called": 0,
                "rows_written": 0,
                "error": reason,
            }
    as_of = datetime.datetime.now(VN_TZ).date()
    first_day = as_of - datetime.timedelta(days=n_days - 1)
    day_list = [first_day + datetime.timedelta(days=i) for i in range(n_days)]

    # Session lock riêng (xem docstring module): giữ transaction mở suốt
    # lần sync để connection — và lock theo session — không về pool.
    lock_session = db.connect()
    app_session = db.connect()
    acm_session = db.connect_acm()
    functions_called = 0
    rows_written = 0
    errors: list[str] = []
    try:
        locked = (
            await lock_session.execute(
                select(func.pg_try_advisory_lock(ADVISORY_LOCK_KEY))
            )
        ).scalar()
        if not locked:
            logger.info("ACM sync bỏ qua: 1 worker khác đang sync (lock).")
            return {
                "status": "skipped",
                "functions_called": 0,
                "rows_written": 0,
                "error": "advisory lock đang giữ bởi worker khác",
            }

        async def _run_step(
            name: str,
            fetch: Callable[[], Awaitable],
            model,
            pk_cols: tuple[str, ...],
            to_rows: Callable[[object], list[dict]],
        ) -> None:
            """1 function: gọi ACM rồi upsert; hỏng thì ghi lỗi và đi tiếp."""
            nonlocal functions_called, rows_written
            try:
                result = await fetch()
            except Exception as exc:  # noqa: BLE001 - hỏng 1 function không dừng sync
                await acm_session.rollback()
                errors.append(f"{name}: {exc}")
                logger.warning("ACM sync: %s lỗi khi gọi function: %s", name, exc)
                return
            try:
                n = await _upsert(app_session, model, to_rows(result), pk_cols)
            except Exception as exc:  # noqa: BLE001 - hỏng 1 function không dừng sync
                await app_session.rollback()
                errors.append(f"{name} (upsert): {exc}")
                logger.warning("ACM sync: %s lỗi khi upsert: %s", name, exc)
                return
            functions_called += 1
            rows_written += n

        # Daily: timeseries 1 lần gọi cho cả khoảng; 3 function + places
        # từng ngày (trả aggregate cả cửa sổ nên muốn theo ngày phải gọi
        # từng ngày (d, d) — xem dong-bo-acm-ve-app-db.md §2).
        await _run_step(
            "fn_reach_timeseries",
            lambda: acm_fn.reach_timeseries(
                acm_session,
                acm_fn.FnReachTimeseriesParams(
                    grain="day", from_date=first_day, to_date=as_of
                ),
            ),
            AcmTimeseriesDaily,
            ("period_date",),
            lambda rows: [
                {
                    "period_date": r.period_start,
                    "views": r.views,
                    "avg_views_per_day": r.avg_views_per_day,
                }
                for r in rows
            ],
        )
        for day in day_list:
            await _run_step(
                f"fn_reach_by_province({day})",
                lambda d=day: acm_fn.reach_by_province(
                    acm_session,
                    acm_fn.FnReachByProvinceParams(from_date=d, to_date=d),
                ),
                AcmProvinceDaily,
                ("day", "province_code"),
                lambda rows, d=day: [
                    {
                        "day": d,
                        "province_code": r.province_code,
                        "province_name": r.province_name,
                        "region_name": r.region_name,
                        "mien": _blank(r.mien),
                        "views": r.views,
                        "avg_views_per_day": r.avg_views_per_day,
                        "places": r.places,
                        "partners": r.partners,
                        "top_categories": r.top_categories,
                    }
                    for r in rows
                ],
            )
            await _run_step(
                f"fn_reach_by_category({day})",
                lambda d=day: acm_fn.reach_by_category(
                    acm_session,
                    acm_fn.FnReachByCategoryParams(from_date=d, to_date=d),
                ),
                AcmCategoryDaily,
                ("day", "business_category"),
                lambda rows, d=day: [
                    {
                        "day": d,
                        "business_category": _blank(r.business_category),
                        "places": r.places,
                        "partners": r.partners,
                        "views": r.views,
                        "avg_views_per_day": r.avg_views_per_day,
                        "views_share_pct": r.views_share_pct,
                    }
                    for r in rows
                ],
            )
            await _run_step(
                f"fn_reach_by_mien({day})",
                lambda d=day: acm_fn.reach_by_mien(
                    acm_session,
                    acm_fn.FnReachByMienParams(from_date=d, to_date=d),
                ),
                AcmMienDaily,
                ("day", "mien"),
                lambda rows, d=day: [
                    {
                        "day": d,
                        "mien": _blank(r.mien),
                        "views": r.views,
                        "avg_views_per_day": r.avg_views_per_day,
                        "places": r.places,
                        "provinces": r.provinces,
                    }
                    for r in rows
                ],
            )
            await _run_step(
                f"fn_places_by_category_mien({day})",
                lambda d=day: acm_fn.places_by_category_mien(
                    acm_session,
                    acm_fn.FnPlacesByCategoryMienParams(to_date=d),
                ),
                AcmPlacesCategoryMien,
                ("day", "business_category", "mien"),
                lambda rows, d=day: [
                    {
                        "day": d,
                        "business_category": _blank(r.business_category),
                        "mien": _blank(r.mien),
                        "places": r.places,
                    }
                    for r in rows
                ],
            )

        # Window: KPI + top partners không tách được theo ngày (distinct
        # toàn cửa sổ) nên sync snapshot theo từng cửa sổ chuẩn.
        # Danh sách tỉnh cho call KPI + top-partners theo tỉnh: distinct mã
        # tỉnh đã sync trong acm_province_daily (daily chạy trước trong
        # cùng lần sync nên đủ 34 tỉnh ngay từ lần sync đầu; chỉ khi
        # daily không ra tỉnh nào mới chỉ sync hàng toàn quốc).
        try:
            province_codes = list(
                (
                    await app_session.execute(
                        select(AcmProvinceDaily.province_code)
                        .distinct()
                        .order_by(AcmProvinceDaily.province_code)
                    )
                )
                .scalars()
                .all()
            )
        except Exception:
            await app_session.rollback()
            logger.warning(
                "ACM sync: không lấy được danh sách tỉnh cho top-partners "
                "theo tỉnh — chỉ sync hàng toàn quốc",
                exc_info=True,
            )
            province_codes = []
        # Joint tỉnh x loại theo ngày (repo call): 34 call/ngày cho
        # ACM_SYNC_JOINT_DAYS ngày gần nhất của lần sync này.
        joint_days = day_list[-max(0, min(n_days, config.ACM_SYNC_JOINT_DAYS)):] if config.ACM_SYNC_JOINT_DAYS > 0 else []
        for day in joint_days:
            for code in province_codes:
                await _run_step(
                    f"fn_reach_by_category({day}, {code})",
                    lambda d=day, c=code: acm_fn.reach_by_category(
                        acm_session,
                        acm_fn.FnReachByCategoryParams(
                            from_date=d, to_date=d, province_code=c
                        ),
                    ),
                    AcmProvinceCategoryDaily,
                    ("day", "province_code", "business_category"),
                    lambda rows, d=day, c=code: [
                        {
                            "day": d,
                            "province_code": c,
                            "business_category": _blank(r.business_category),
                            "places": r.places,
                            "partners": r.partners,
                            "views": r.views,
                            "avg_views_per_day": r.avg_views_per_day,
                            "views_share_pct": r.views_share_pct,
                        }
                        for r in rows
                    ],
                )
        for window in win_days:
            win_from = as_of - datetime.timedelta(days=window - 1)
            # KPI window: hàng toàn quốc (province_code '') + 1 call /
            # tỉnh để snapshot lọc tỉnh/miền đọc nguồn window thay vì
            # daily (views daily có thể = 0 khi sync tăng dần chưa
            # backfill). Chi phí thêm: 3 cửa sổ x số tỉnh call/run.
            await _run_step(
                f"fn_network_kpi({window}d)",
                lambda wf=win_from: acm_fn.network_kpi(
                    acm_session,
                    acm_fn.FnNetworkKpiParams(from_date=wf, to_date=as_of),
                ),
                AcmKpiWindow,
                ("window_days", "as_of", "province_code"),
                lambda row, w=window: _kpi_window_rows(row, w, as_of, ""),
            )
            for code in province_codes:
                await _run_step(
                    f"fn_network_kpi({window}d, {code})",
                    lambda wf=win_from, c=code: acm_fn.network_kpi(
                        acm_session,
                        acm_fn.FnNetworkKpiParams(
                            from_date=wf, to_date=as_of, province_code=c
                        ),
                    ),
                    AcmKpiWindow,
                    ("window_days", "as_of", "province_code"),
                    lambda row, w=window, c=code: _kpi_window_rows(
                        row, w, as_of, c
                    ),
                )
            # Top partners: giữ call toàn quốc (province_code '' — phục vụ
            # view không lọc) + thêm 1 call / tỉnh (limit 100 để re-rank
            # theo miền được chính xác: top-10 mỗi tỉnh có thể sót
            # workspace đứng #11 ở từng tỉnh nhưng top theo tổng miền).
            # Chi phí: 3 cửa sổ x (1 + số tỉnh) call thay vì 3 call.
            await _run_step(
                f"fn_top_partners({window}d)",
                lambda wf=win_from: acm_fn.top_partners(
                    acm_session,
                    acm_fn.FnTopPartnersParams(
                        from_date=wf, to_date=as_of, limit=10
                    ),
                ),
                AcmTopPartnersWindow,
                ("window_days", "as_of", "province_code", "workspace_id"),
                lambda rows, w=window: [
                    {
                        "window_days": w,
                        "as_of": as_of,
                        "province_code": "",
                        "workspace_id": r.workspace_id,
                        "rank": r.rank,
                        "workspace_name": r.workspace_name,
                        "workspace_class": r.workspace_class,
                        "business_category": _blank(r.business_category),
                        "views": r.views,
                        "places": r.places,
                    }
                    for r in rows
                ],
            )
            for code in province_codes:
                await _run_step(
                    f"fn_top_partners({window}d, {code})",
                    lambda wf=win_from, c=code: acm_fn.top_partners(
                        acm_session,
                        acm_fn.FnTopPartnersParams(
                            from_date=wf, to_date=as_of, limit=100,
                            province_code=c,
                        ),
                    ),
                    AcmTopPartnersWindow,
                    ("window_days", "as_of", "province_code", "workspace_id"),
                    lambda rows, w=window, c=code: [
                        {
                            "window_days": w,
                            "as_of": as_of,
                            "province_code": c,
                            "workspace_id": r.workspace_id,
                            "rank": r.rank,
                            "workspace_name": r.workspace_name,
                            "workspace_class": r.workspace_class,
                            "business_category": _blank(r.business_category),
                            "views": r.views,
                            "places": r.places,
                        }
                        for r in rows
                    ],
                )

        if errors and functions_called == 0:
            status = "failed"
        elif errors:
            status = "partial"
        else:
            status = "ok"
        error_text = "; ".join(errors) if errors else None
        try:
            app_session.add(
                AcmSyncRun(
                    finished_at=datetime.datetime.now(datetime.UTC),
                    status=status,
                    functions_called=functions_called,
                    rows_written=rows_written,
                    error=error_text,
                )
            )
            await app_session.commit()
        except Exception:
            await app_session.rollback()
            logger.exception("ACM sync: không ghi được dòng acm_sync_runs")
        logger.info(
            "ACM sync xong: status=%s functions=%s rows=%s",
            status,
            functions_called,
            rows_written,
        )
        if rows_written > 0:
            await _invalidate_data_cache()
        return {
            "status": status,
            "functions_called": functions_called,
            "rows_written": rows_written,
            "error": error_text,
        }
    finally:
        try:
            await lock_session.execute(
                select(func.pg_advisory_unlock(ADVISORY_LOCK_KEY))
            )
        except Exception:
            logger.debug("ACM sync: nhả advisory lock lỗi", exc_info=True)
        try:
            await lock_session.rollback()
        except Exception:
            logger.debug("ACM sync: rollback lock session lỗi", exc_info=True)
        for session in (lock_session, app_session, acm_session):
            try:
                await session.close()
            except Exception:
                logger.debug("ACM sync: đóng session lỗi", exc_info=True)


class AcmSyncWorker:
    """Worker đồng bộ ACM (cùng mẫu ExportWorker): lần đầu chạy 60s sau"""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False
        self._busy = False
        self._next_run_at: datetime.datetime | None = None

    @property
    def is_running(self) -> bool:
        """Đang chạy 1 lần sync (theo lịch hoặc trigger tay) không."""
        return self._busy

    @property
    def next_run_at(self) -> datetime.datetime | None:
        """Lần chạy theo lịch kế tiếp (ước tính), None khi worker chưa start."""
        return self._next_run_at

    def _acquire(self) -> bool:
        """Chiếm cờ chạy (đồng bộ, không await giữa check/set nên không race trên 1 loop)."""
        if self._busy:
            return False
        self._busy = True
        return True

    def _release(self) -> None:
        self._busy = False

    async def _do_run(
        self, days: int | None = None, windows: tuple[int, ...] | None = None
    ) -> dict:
        """Chạy 1 lần sync + cập nhật next_run_at (gọi khi đã chiếm cờ)."""
        result = await run_sync_once(days=days, windows=windows)
        self._next_run_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
            seconds=config.ACM_SYNC_INTERVAL_SECONDS
        )
        return result

    async def _run_guarded(
        self, days: int | None = None, windows: tuple[int, ...] | None = None
    ) -> dict | None:
        """Chạy 1 lần sync có cờ busy (trả None khi đang bận — bỏ qua kỳ này)."""
        if not self._acquire():
            logger.info("ACM sync worker: đang chạy 1 lần sync khác, bỏ qua kỳ này.")
            return None
        try:
            return await self._do_run(days=days, windows=windows)
        finally:
            self._release()

    async def _triggered_run(
        self, days: int | None = None, windows: tuple[int, ...] | None = None
    ) -> None:
        """Lần chạy do API trigger (nền): log kết quả, không raise ra ngoài."""
        try:
            result = await self._do_run(days=days, windows=windows)
            logger.info("ACM sync worker: lần chạy trigger xong: %s", result)
        except Exception:
            logger.exception("ACM sync worker: lần chạy trigger lỗi")
        finally:
            self._release()

    def run_now(
        self, days: int | None = None, windows: tuple[int, ...] | None = None
    ) -> bool:
        """Trigger chạy ngay (API admin): False khi worker đang chạy (API trả 409)."""
        if not self._acquire():
            return False
        asyncio.create_task(self._triggered_run(days=days, windows=windows))
        return True

    async def _loop(self) -> None:
        await asyncio.sleep(_FIRST_RUN_DELAY_SECONDS)
        while self._running:
            try:
                result = await self._run_guarded()
                if result is not None:
                    logger.info("ACM sync worker: kỳ sync xong: %s", result)
            except Exception:
                logger.exception("ACM sync worker: kỳ sync lỗi")
            await asyncio.sleep(config.ACM_SYNC_INTERVAL_SECONDS)

    def start(self) -> None:
        if self._task is not None:
            return
        self._running = True
        self._next_run_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
            seconds=_FIRST_RUN_DELAY_SECONDS
        )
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


acm_sync_worker = AcmSyncWorker()
