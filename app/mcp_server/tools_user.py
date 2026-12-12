"""Tool role `user` — chỉ đọc bảng acm_* trong DATABASE_URL."""

from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from .. import db
from ..data_api import queries
from ..dependencies.auth import Identity
from ..permissions import policy
from ..repositories import acm_read_repo

_LEAD = Identity(tier="lead")


def _err(exc: Exception) -> RuntimeError:
    """AppError/DB error -> RuntimeError với message gốc (không traceback)."""
    msg = getattr(exc, "message", None) or str(exc) or exc.__class__.__name__
    return RuntimeError(msg)


def _dump(payload: dict) -> dict:
    """Đảm bảo payload JSON-serializable (date/datetime -> chuỗi)."""
    return json.loads(json.dumps(payload, ensure_ascii=False, default=str))


def register_user_tools(server: MCPServer) -> None:
    """Đăng ký 8 tool đọc của role `user` lên 1 MCPServer."""

    @server.tool()
    async def get_snapshot(days: int = 30) -> dict:
        """Tổng toàn quốc (views/places/partners/tỉnh) trong cửa sổ N ngày gần nhất."""
        session = db.connect()
        try:
            out = await queries.snapshot(session, _LEAD, days)
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)

    @server.tool()
    async def get_timeseries(
        metric: str = "views",
        granularity: str = "day",
        from_date: str | None = None,
        to_date: str | None = None,
        region: str | None = None,
        province: str | None = None,
        venue_type: str | None = None,
    ) -> dict:
        """Chuỗi views theo ngày/tuần/tháng (+ kỳ trước, chênh lệch %). metric chỉ nhận views."""
        if metric != "views":
            raise ValueError("metric chỉ nhận 'views' (bảng sync ACM chỉ có views).")
        session = db.connect()
        try:
            out = await queries.timeseries(
                session, _LEAD, metric, from_date, to_date,
                region, province, venue_type, granularity,
            )
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)

    @server.tool()
    async def get_breakdown(
        metric: str = "views",
        by: str = "province",
        from_date: str | None = None,
        to_date: str | None = None,
        region: str | None = None,
        province: str | None = None,
        venue_type: str | None = None,
    ) -> dict:
        """Breakdown views theo chiều: venue_type | province | region. metric chỉ nhận views."""
        if metric != "views":
            raise ValueError("metric chỉ nhận 'views' (bảng sync ACM chỉ có views).")
        if by not in ("venue_type", "province", "region"):
            raise ValueError("by chỉ nhận venue_type|province|region.")
        session = db.connect()
        try:
            out = await queries.breakdown(
                session, _LEAD, metric, by, None, from_date, to_date,
                region, province, venue_type,
            )
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)

    @server.tool()
    async def get_top_provinces(
        from_date: str | None = None,
        to_date: str | None = None,
        limit: int = 10,
    ) -> dict:
        """Leaderboard tỉnh theo tổng views trong cửa sổ (rank tính lại, tối đa 34 tỉnh)."""
        limit = max(1, min(int(limit), 34))
        session = db.connect()
        try:
            out = await queries.top_provinces(session, _LEAD, from_date, to_date, limit)
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)

    @server.tool()
    async def get_top_partners(window_days: int = 30) -> dict:
        """Top đối tác theo views, 1 khung đã sync D7/D30/D90/D365 (window_days=7|30|90|365)."""
        if window_days not in policy.WINDOW_DAYS:
            raise ValueError("window_days chỉ nhận 7|30|90|365.")
        session = db.connect()
        try:
            out = await queries.top_partners(session, _LEAD, window_days)
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)

    @server.tool()
    async def get_places_by_category_mien(date: str | None = None) -> dict:
        """Ma trận địa điểm theo loại × miền, 1 ngày (mặc định ngày mới nhất)."""
        session = db.connect()
        try:
            out = await queries.places_by_category_mien(session, _LEAD, date)
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)

    @server.tool()
    async def get_meta(locale: str = "vi") -> dict:
        """Danh sách chiều (tỉnh/loại/ngành/định dạng) + nhãn + ngưỡng gộp."""
        session = db.connect()
        try:
            out = await queries.meta(session, locale)
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)

    @server.tool()
    async def get_etl_status() -> dict:
        """Trạng thái sync ACM: ngày dữ liệu mới nhất + stale hay ok."""
        session = db.connect()
        try:
            out = await acm_read_repo.etl_status_payload(session)
        except Exception as exc:
            raise _err(exc) from exc
        finally:
            await session.close()
        return _dump(out)
