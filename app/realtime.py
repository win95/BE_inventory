"""Vòng lặp nền tăng trưởng số liệu mẫu (tran 18/11/2026, app/growth.py).

Mỗi chu kỳ REALTIME_INTERVAL_SECONDS (30 giây) cộng dồn số liệu mẫu vào
SQLite (`network_stats`) — nguồn ETL /v1 đọc (xem
GROWTH_ENABLED=false khi có nguồn thật / pipeline DWH.

Kênh SSE `/api/events/stats` (R1) đã xoá — Frontend đọc số liệu qua Data
API /v1 (snapshot/timeseries/...).

Hiện không gắn vào lifespan (`app/main.py` — xem comment) cho tới khi
bật lại; module giữ nguyên để dùng sau.
"""

import asyncio
import logging

from . import config, db, growth

logger = logging.getLogger("awing.realtime")


class GrowthWorker:
    """Một tác vụ nền duy nhất áp tăng trưởng mỗi chu kỳ."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False

    def _apply_once(self) -> None:
        conn = db.connect()
        try:
            grown = growth.apply_growth(conn)
        finally:
            conn.close()
        if grown:
            logger.info("Growth loop: tăng trưởng %s", grown)

    async def _loop(self) -> None:
        while self._running:
            if config.GROWTH_ENABLED:
                try:
                    self._apply_once()
                except Exception:  # noqa: BLE001 - kỳ lỗi thì bỏ qua, kỳ sau bù
                    logger.exception("Growth loop: tăng trưởng lỗi kỳ này")
            await asyncio.sleep(config.REALTIME_INTERVAL_SECONDS)

    def start(self) -> None:
        if self._task is not None or not config.GROWTH_ENABLED:
            return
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


growth_worker = GrowthWorker()
