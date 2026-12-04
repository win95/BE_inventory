"""Tool role `root` — tất cả tool `user` + 7 tool gọi TRỰC TIẾP function ACM.

Dùng lại ``app/repositories/acm_functions.py`` (Params/Row Pydantic đã có;
``text()`` + bind params là ngoại lệ D-1.5-01). Session ACM qua
``db.connect_acm()`` (read-only). Tham số y hệt function gốc, trả đúng
Row model (serialize sang dict).

- `root` là truy cập TRỰC TIẾP, KHÔNG qua tier /v1 (không qua
  check_metric/403 views=lead) — đó chính là định nghĩa của mức này.
  Vẫn read-only (function đều STABLE, session ACM read-only).
- ACMBASE_URL chưa set → fallback dùng app engine (hành vi hiện tại):
  function ``reporting.*`` không tồn tại trên app DB → tool raise lỗi
  rõ ràng (không 500 mù).
"""

from __future__ import annotations

import datetime

from mcp.server.mcpserver import MCPServer

from .. import db
from ..repositories import acm_functions
from .tools_user import _dump, register_user_tools


def _parse_date(value: str, name: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} phải dạng YYYY-MM-DD.") from None


def _check_acm_configured() -> None:
    if not db.acm_url_configured():
        raise RuntimeError(
            "ACMBASE_URL chưa set — tool root đọc trực tiếp function "
            "reporting.* trên ACM, không chạy được trên app DB (fallback "
            "DATABASE_URL không có schema reporting)."
        )


def register_root_tools(server: MCPServer) -> None:
    """Đăng ký 8 tool user + 7 tool ACM lên 1 MCPServer (role root)."""
    register_user_tools(server)

    @server.tool()
    async def acm_network_kpi(
        p_from: str,
        p_to: str,
        p_province_code: str | None = None,
        p_business_category: str | None = None,
        p_is_network: bool | None = None,
    ) -> dict:
        """KPI mạng lưới trực tiếp từ ACM (1 dòng: views/places/partners/tỉnh)."""
        _check_acm_configured()
        params = acm_functions.FnNetworkKpiParams(
            from_date=_parse_date(p_from, "p_from"),
            to_date=_parse_date(p_to, "p_to"),
            province_code=p_province_code,
            business_category=p_business_category,
            is_network=p_is_network,
        )
        session = db.connect_acm()
        try:
            row = await acm_functions.network_kpi(session, params)
        except Exception as exc:
            raise RuntimeError(
                "Gọi reporting.fn_network_kpi thất bại (kiểm tra ACMBASE_URL / "
                f"function reporting.*): {getattr(exc, 'message', None) or exc}"
            ) from exc
        finally:
            await session.close()
        if row is None:
            raise RuntimeError("reporting.fn_network_kpi không trả dòng nào.")
        return _dump(row.model_dump(mode="json"))

    @server.tool()
    async def acm_reach_by_province(
        p_from: str,
        p_to: str,
        p_business_category: str | None = None,
        p_is_network: bool | None = None,
    ) -> dict:
        """Reach theo tỉnh trực tiếp từ ACM (đủ 34 tỉnh, tỉnh không số liệu = 0)."""
        _check_acm_configured()
        params = acm_functions.FnReachByProvinceParams(
            from_date=_parse_date(p_from, "p_from"),
            to_date=_parse_date(p_to, "p_to"),
            business_category=p_business_category,
            is_network=p_is_network,
        )
        session = db.connect_acm()
        try:
            rows = await acm_functions.reach_by_province(session, params)
        except Exception as exc:
            raise RuntimeError(
                "Gọi reporting.fn_reach_by_province thất bại (kiểm tra ACMBASE_URL / "
                f"function reporting.*): {getattr(exc, 'message', None) or exc}"
            ) from exc
        finally:
            await session.close()
        return {"rows": [r.model_dump(mode="json") for r in rows]}

    @server.tool()
    async def acm_reach_by_category(
        p_from: str,
        p_to: str,
        p_province_code: str | None = None,
        p_is_network: bool | None = None,
    ) -> dict:
        """Reach theo loại địa điểm trực tiếp từ ACM."""
        _check_acm_configured()
        params = acm_functions.FnReachByCategoryParams(
            from_date=_parse_date(p_from, "p_from"),
            to_date=_parse_date(p_to, "p_to"),
            province_code=p_province_code,
            is_network=p_is_network,
        )
        session = db.connect_acm()
        try:
            rows = await acm_functions.reach_by_category(session, params)
        except Exception as exc:
            raise RuntimeError(
                "Gọi reporting.fn_reach_by_category thất bại (kiểm tra ACMBASE_URL / "
                f"function reporting.*): {getattr(exc, 'message', None) or exc}"
            ) from exc
        finally:
            await session.close()
        return {"rows": [r.model_dump(mode="json") for r in rows]}

    @server.tool()
    async def acm_reach_by_mien(
        p_from: str,
        p_to: str,
        p_business_category: str | None = None,
        p_is_network: bool | None = None,
    ) -> dict:
        """Reach theo miền trực tiếp từ ACM."""
        _check_acm_configured()
        params = acm_functions.FnReachByMienParams(
            from_date=_parse_date(p_from, "p_from"),
            to_date=_parse_date(p_to, "p_to"),
            business_category=p_business_category,
            is_network=p_is_network,
        )
        session = db.connect_acm()
        try:
            rows = await acm_functions.reach_by_mien(session, params)
        except Exception as exc:
            raise RuntimeError(
                "Gọi reporting.fn_reach_by_mien thất bại (kiểm tra ACMBASE_URL / "
                f"function reporting.*): {getattr(exc, 'message', None) or exc}"
            ) from exc
        finally:
            await session.close()
        return {"rows": [r.model_dump(mode="json") for r in rows]}

    @server.tool()
    async def acm_reach_timeseries(
        p_grain: str,
        p_from: str,
        p_to: str,
        p_province_code: str | None = None,
        p_business_category: str | None = None,
        p_is_network: bool | None = None,
    ) -> dict:
        """Reach theo ngày/tuần/tháng trực tiếp từ ACM (p_grain: day|week|month)."""
        if p_grain not in ("day", "week", "month"):
            raise ValueError("p_grain chỉ nhận day|week|month.")
        _check_acm_configured()
        params = acm_functions.FnReachTimeseriesParams(
            grain=p_grain,  # type: ignore[arg-type] — đã validate ở trên
            from_date=_parse_date(p_from, "p_from"),
            to_date=_parse_date(p_to, "p_to"),
            province_code=p_province_code,
            business_category=p_business_category,
            is_network=p_is_network,
        )
        session = db.connect_acm()
        try:
            rows = await acm_functions.reach_timeseries(session, params)
        except Exception as exc:
            raise RuntimeError(
                "Gọi reporting.fn_reach_timeseries thất bại (kiểm tra ACMBASE_URL / "
                f"function reporting.*): {getattr(exc, 'message', None) or exc}"
            ) from exc
        finally:
            await session.close()
        return {"rows": [r.model_dump(mode="json") for r in rows]}

    @server.tool()
    async def acm_top_partners(
        p_from: str,
        p_to: str,
        p_limit: int | None = None,
        p_province_code: str | None = None,
        p_business_category: str | None = None,
        p_is_network: bool | None = None,
    ) -> dict:
        """Top đối tác theo views trực tiếp từ ACM (p_limit mặc định 10)."""
        _check_acm_configured()
        params = acm_functions.FnTopPartnersParams(
            from_date=_parse_date(p_from, "p_from"),
            to_date=_parse_date(p_to, "p_to"),
            limit=p_limit,
            province_code=p_province_code,
            business_category=p_business_category,
            is_network=p_is_network,
        )
        session = db.connect_acm()
        try:
            rows = await acm_functions.top_partners(session, params)
        except Exception as exc:
            raise RuntimeError(
                "Gọi reporting.fn_top_partners thất bại (kiểm tra ACMBASE_URL / "
                f"function reporting.*): {getattr(exc, 'message', None) or exc}"
            ) from exc
        finally:
            await session.close()
        return {"rows": [r.model_dump(mode="json") for r in rows]}

    @server.tool()
    async def acm_places_by_category_mien(p_to: str | None = None) -> dict:
        """Địa điểm theo loại × miền trực tiếp từ ACM (p_to mặc định ngày hiện tại)."""
        _check_acm_configured()
        params = acm_functions.FnPlacesByCategoryMienParams(
            to_date=_parse_date(p_to, "p_to") if p_to else None
        )
        session = db.connect_acm()
        try:
            rows = await acm_functions.places_by_category_mien(session, params)
        except Exception as exc:
            raise RuntimeError(
                "Gọi reporting.fn_places_by_category_mien thất bại (kiểm tra "
                f"ACMBASE_URL / function reporting.*): {getattr(exc, 'message', None) or exc}"
            ) from exc
        finally:
            await session.close()
        return {"rows": [r.model_dump(mode="json") for r in rows]}
