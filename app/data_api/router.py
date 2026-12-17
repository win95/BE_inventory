"""Router Data API /v1/* (BE 31-38, Docs §8.3)."""

import logging
from pathlib import Path

import sqlalchemy.exc
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from .. import access_log, db, rate_limit
from ..core import config
from ..core.errors import error_response as _error
from ..core.exceptions import AppError, ForbiddenError, InvalidTokenError, _Unauthorized
from ..dependencies.auth import Identity, deny, resolve_identity
from ..dependencies.rate_limit import check_rate_limit
from ..permissions import policy
from ..permissions.data import (
    check_breakdown,
    check_hex_res,
    check_hex_res_scope,
    check_metric,
)
from ..repositories import acm_read_repo
from ..repositories import export_jobs as export_jobs_repo
from ..schemas import ExportRequest
from . import cache, exports, queries
from . import params as v1_params

router = APIRouter()

logger = logging.getLogger(__name__)


def _param_error(exc: v1_params.ParamValidationError) -> JSONResponse:
    return _error(400, exc.code, exc.message)


async def _identity(request: Request, session: AsyncSession) -> Identity:
    try:
        return await resolve_identity(request, session)
    except InvalidTokenError as exc:
        raise _Unauthorized(str(exc)) from exc


async def _rate_limit(request: Request, identity: Identity) -> JSONResponse | None:
    if identity.tier == "guest":
        key = "v1:ip:" + rate_limit.client_ip(request)
    else:
        key = "v1:" + identity.rate_key
    return await check_rate_limit(key, config.DATA_API_RATE_LIMIT_PER_MINUTE)


async def _log_access(identity: Identity, endpoint: str, params: dict) -> None:
    """Ghi lịch sử truy cập Data API (BE 41) — chỉ lead/user có email."""
    if identity.tier in ("lead", "account") and identity.email:
        path = endpoint if endpoint.startswith("/") else f"/v1/{endpoint}"
        await access_log.log_data_access(
            identity.email, identity.lead_id, path, params
        )


def _cache_scope(identity: Identity) -> str:
    """Phần "phạm vi" của cache key. Lead+Khu vực/Ngành có kết quả lọc theo"""
    if identity.tier != "lead":
        return identity.tier
    regions = ",".join(sorted(identity.regions))
    return f"lead[r={regions};i={identity.industry or ''}]"


async def _cached_or_query(
    identity: Identity, endpoint: str, params: dict, query_fn,
):
    key = cache.make_key(_cache_scope(identity), endpoint, params)
    cached = await cache.get(key)
    if cached is not None:
        await _log_access(identity, endpoint, params)
        return cached
    try:
        result = await query_fn()
    except (sqlalchemy.exc.DBAPIError, sqlalchemy.exc.TimeoutError) as exc:
        # Stale-serving (Phase 1.5, quyết định 2026-12-03): DB mất kết nối
        # thì trả bản cache cũ (kể cả hết TTL) thay vì 503; chỉ 503 khi
        # kho stale cũng trống. Không thêm field vào body — chỉ header
        # X-Awing-Stale + log server (ít phá contract nhất).
        # Cơ chế này không biết session trỏ DB nào: hôm nay nó bắt lỗi
        # DATABASE_URL, sau khi bind /v1 sang ACM (chờ danh sách function)
        # nó bắt lỗi ACM mà không cần sửa lại.
        stale = await cache.get_stale(key)
        if stale is not None:
            logger.warning(
                "stale-serving %s (DB lỗi kết nối: %s)", endpoint, exc
            )
            await _log_access(identity, endpoint, params)
            return JSONResponse(content=stale, headers={"X-Awing-Stale": "1"})
        raise queries.NoDataError("DB không khả dụng và không có cache cũ") from exc
    await cache.set(key, result, identity.tier)
    await _log_access(identity, endpoint, params)
    return result


@router.get("/v1/meta")
async def get_meta(
    request: Request,
    locale: str = Query("vi"),
    session: AsyncSession = Depends(db.get_app_session),
):
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        locale_n = v1_params.normalize_locale(locale)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        return await _cached_or_query(
            identity,
            "meta",
            v1_params.cache_params(locale=locale_n),
            lambda: queries.meta(session, locale_n),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))


@router.get("/v1/snapshot")
async def get_snapshot(
    request: Request,
    days: int = Query(7, ge=1, le=366),
    region: str | None = Query(None),
    province: str | None = Query(None),
    category: str | None = Query(None),
    venue_type: str | None = Query(None),
    month: str | None = Query(None),
    from_: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        days_n = v1_params.normalize_snapshot_days(days)
        region_n = v1_params.normalize_region(region)
        province_n = await v1_params.normalize_province(session, province)
        category_n = v1_params.merge_category(
            await v1_params.normalize_venue_type(session, venue_type),
            await v1_params.normalize_venue_type(session, category),
        )
        month_n = v1_params.normalize_month(month)
        from_n = v1_params.normalize_date(from_)
        to_n = v1_params.normalize_date(to)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    # Như timeseries/breakdown: kiểm tra quyền từng metric trả về.
    # Khách vẫn xem connections/venues/partners — chỉ ẩn views.
    # Kiểm tra lặng (policy.metric_allowed, không log): snapshot của
    # guest là request thường, ghi [DATA_API_DENY] mỗi lần sẽ ồn log.
    show_views = policy.metric_allowed(identity.tier, "views")
    try:
        return await _cached_or_query(
            identity,
            "snapshot",
            v1_params.cache_params(
                days=days_n, region=region_n, province=province_n,
                category=category_n, month=month_n,
                **({"from": from_n} if from_n else {}), to=to_n,
            ),
            # show_views chỉ phụ thuộc tầng; cache scope đã tách theo
            # tầng (guest / lead[...] / account) nên bản cache không
            # lẫn views giữa các tầng.
            lambda: queries.snapshot(
                session, identity, days_n, include_views=show_views,
                region=region_n, province=province_n, category=category_n,
                month=month_n, from_s=from_n, to_s=to_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))


@router.get("/v1/timeseries")
async def get_timeseries(
    request: Request,
    metric: str = Query("connections"),
    from_: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    region: str | None = Query(None),
    province: str | None = Query(None),
    venue_type: str | None = Query(None),
    category: str | None = Query(None),
    month: str | None = Query(None),
    granularity: str = Query("day"),
    session: AsyncSession = Depends(db.get_app_session),
):
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        metric_n = v1_params.normalize_metric(metric)
        granularity_n = v1_params.normalize_granularity(granularity)
        region_n = v1_params.normalize_region(region)
        from_n = v1_params.normalize_date(from_)
        to_n = v1_params.normalize_date(to)
        province_n = await v1_params.normalize_province(session, province)
        venue_type_n = v1_params.merge_category(
            await v1_params.normalize_venue_type(session, venue_type),
            await v1_params.normalize_venue_type(session, category),
        )
        month_n = v1_params.normalize_month(month)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        check_metric(identity, metric_n)
        if venue_type_n:
            # Lọc theo venue_type = lộ số theo loại địa điểm -> cùng quyền
            # với breakdown by=venue_type (không lặp từng loại để vòng qua).
            check_breakdown(identity, "venue_type")
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    cache_p = v1_params.cache_params(
        metric=metric_n,
        to=to_n,
        region=region_n,
        province=province_n,
        venue_type=venue_type_n,
        month=month_n,
        granularity=granularity_n,
    )
    if from_n is not None:
        cache_p["from"] = from_n
    try:
        return await _cached_or_query(
            identity, "timeseries", cache_p,
            lambda: queries.timeseries(
                session, identity, metric_n, from_n, to_n, region_n,
                province_n, venue_type_n, granularity_n, month=month_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except AppError as exc:
        # Wave 2B: queries raise invalid_param() -> AppError (khong phai
        # ValueError) — bat rieng de giu 400 INVALID_PARAM nhu cu.
        return _error(exc.status, exc.code, exc.message)
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.get("/v1/breakdown")
async def get_breakdown(
    request: Request,
    metric: str = Query("connections"),
    by: str = Query("venue_type"),
    split_by: str | None = Query(None),
    from_: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    region: str | None = Query(None),
    province: str | None = Query(None),
    venue_type: str | None = Query(None),
    category: str | None = Query(None),
    month: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        metric_n = v1_params.normalize_metric(metric)
        by_n = v1_params.normalize_dimension("by", by)
        split_by_n = v1_params.normalize_optional_dimension("split_by", split_by)
        region_n = v1_params.normalize_region(region)
        from_n = v1_params.normalize_date(from_)
        to_n = v1_params.normalize_date(to)
        province_n = await v1_params.normalize_province(session, province)
        venue_type_n = v1_params.merge_category(
            await v1_params.normalize_venue_type(session, venue_type),
            await v1_params.normalize_venue_type(session, category),
        )
        month_n = v1_params.normalize_month(month)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        check_metric(identity, metric_n)
        check_breakdown(identity, by_n)
        if split_by_n:
            check_breakdown(identity, split_by_n)
        if venue_type_n:
            check_breakdown(identity, "venue_type")
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    cache_p = v1_params.cache_params(
        metric=metric_n,
        by=by_n,
        split_by=split_by_n,
        to=to_n,
        region=region_n,
        province=province_n,
        venue_type=venue_type_n,
        month=month_n,
    )
    if from_n is not None:
        cache_p["from"] = from_n
    try:
        return await _cached_or_query(
            identity, "breakdown", cache_p,
            lambda: queries.breakdown(
                session, identity, metric_n, by_n, split_by_n, from_n, to_n,
                region_n, province_n, venue_type_n, month=month_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except AppError as exc:
        return _error(exc.status, exc.code, exc.message)
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.get("/v1/places/by-category-mien")
async def get_places_by_category_mien(
    request: Request,
    date: str | None = Query(None),
    region: str | None = Query(None),
    province: str | None = Query(None),
    category: str | None = Query(None),
    venue_type: str | None = Query(None),
    month: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    """B2 — ma trận địa điểm theo loại × miền (views mở cho cả 3 tầng,"""
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        date_n = v1_params.normalize_date(date)
        region_n = v1_params.normalize_region(region)
        province_n = await v1_params.normalize_province(session, province)
        category_n = v1_params.merge_category(
            await v1_params.normalize_venue_type(session, venue_type),
            await v1_params.normalize_venue_type(session, category),
        )
        month_n = v1_params.normalize_month(month)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        check_metric(identity, "views")
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    try:
        return await _cached_or_query(
            identity, "places_by_category_mien",
            v1_params.cache_params(
                date=date_n, region=region_n, province=province_n,
                category=category_n, month=month_n,
            ),
            lambda: queries.places_by_category_mien(
                session, identity, date_n, region=region_n, province=province_n,
                category=category_n, month=month_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except AppError as exc:
        return _error(exc.status, exc.code, exc.message)
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.get("/v1/partners/top")
async def get_partners_top(
    request: Request,
    window_days: int = Query(30),
    region: str | None = Query(None),
    province: str | None = Query(None),
    category: str | None = Query(None),
    venue_type: str | None = Query(None),
    month: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    """B3 — top đối tác hạ tầng theo lượt xem (views mở cho cả 3 tầng,"""
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        window_n = v1_params.normalize_window_days(window_days)
        region_n = v1_params.normalize_region(region)
        province_n = await v1_params.normalize_province(session, province)
        category_n = v1_params.merge_category(
            await v1_params.normalize_venue_type(session, venue_type),
            await v1_params.normalize_venue_type(session, category),
        )
        month_n = v1_params.normalize_month(month)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        check_metric(identity, "views")
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    try:
        return await _cached_or_query(
            identity, "partners_top",
            v1_params.cache_params(
                window_days=window_n, region=region_n, province=province_n,
                category=category_n, month=month_n,
            ),
            lambda: queries.top_partners(
                session, identity, window_n, region=region_n, province=province_n,
                category=category_n, month=month_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except AppError as exc:
        return _error(exc.status, exc.code, exc.message)
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.get("/v1/provinces/top")
async def get_provinces_top(
    request: Request,
    from_: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    limit: int = Query(10, ge=1, le=34),
    region: str | None = Query(None),
    province: str | None = Query(None),
    category: str | None = Query(None),
    venue_type: str | None = Query(None),
    month: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    """B4 — leaderboard tỉnh theo tổng lượt xem trong cửa sổ (views mở"""
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        from_n = v1_params.normalize_date(from_)
        to_n = v1_params.normalize_date(to)
        region_n = v1_params.normalize_region(region)
        province_n = await v1_params.normalize_province(session, province)
        category_n = v1_params.merge_category(
            await v1_params.normalize_venue_type(session, venue_type),
            await v1_params.normalize_venue_type(session, category),
        )
        month_n = v1_params.normalize_month(month)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    cache_p = v1_params.cache_params(
        to=to_n, limit=limit, region=region_n, province=province_n,
        category=category_n, month=month_n,
    )
    if from_n is not None:
        cache_p["from"] = from_n
    try:
        check_metric(identity, "views")
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    try:
        return await _cached_or_query(
            identity, "provinces_top", cache_p,
            lambda: queries.top_provinces(
                session, identity, from_n, to_n, limit,
                region=region_n, province=province_n,
                category=category_n, month=month_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except AppError as exc:
        return _error(exc.status, exc.code, exc.message)
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.get("/v1/hexes")
async def get_hexes(
    request: Request,
    res: int | None = Query(None),
    bbox: str | None = Query(None),
    province: str | None = Query(None),
    region: str | None = Query(None),
    date: str | None = Query(None),
    category: str | None = Query(None),
    venue_type: str | None = Query(None),
    month: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        res_n = v1_params.normalize_res(res)
        region_n = v1_params.normalize_region(region)
        date_n = v1_params.normalize_date(date)
        province_n = await v1_params.normalize_province(session, province)
        category_n = v1_params.merge_category(
            await v1_params.normalize_venue_type(session, venue_type),
            await v1_params.normalize_venue_type(session, category),
        )
        month_n = v1_params.normalize_month(month)
        bbox_tuple = v1_params.parse_bbox(bbox)
        bbox_key = v1_params.bbox_cache_string(bbox_tuple)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    if res_n is not None:
        try:
            check_hex_res(identity, res_n)
            # Tài khoản "Như lúc đã mở": res 8 cần khoanh vùng
            # (region/province) — luật ở policy, xem permissions/data.py: check_hex_res_scope.
            check_hex_res_scope(identity, res_n, region_n, province_n)
        except ForbiddenError as exc:
            return _error(403, "FORBIDDEN", exc.message)
    if res_n == 8 and identity.tier == "lead" and identity.is_lead_region:
        # Lead+Khu vực: res 8 chỉ trong khu vực đã chọn — lọc ở tầng query.
        pass
    cache_p = v1_params.cache_params(
        res=res_n,
        bbox=bbox_key,
        province=province_n,
        region=region_n,
        date=date_n,
        category=category_n,
        month=month_n,
    )
    try:
        return await _cached_or_query(
            identity, "hexes", cache_p,
            lambda: queries.hexes(
                session, identity, res_n, bbox_tuple, province_n, region_n, date_n,
                category=category_n, month=month_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except AppError as exc:
        return _error(exc.status, exc.code, exc.message)
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.post("/v1/exports", status_code=201)
async def post_export(
    payload: ExportRequest,
    request: Request,
    session: AsyncSession = Depends(db.get_app_session),
):
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    if identity.tier == "guest":
        deny("export_guest", tier="guest")
        return _error(403, "FORBIDDEN", "Khách không được xuất file — cần xác thực lead.")
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        fmt_n = v1_params.normalize_export_format(payload.format)
        kind_n = v1_params.normalize_export_kind(payload.kind)
        metric_n = v1_params.normalize_metric(payload.metric)
        view_n = v1_params.normalize_export_view(payload.view)
        by_n = v1_params.normalize_dimension("by", payload.by)
        split_by_n = v1_params.normalize_optional_dimension("split_by", payload.split_by)
        region_n = v1_params.normalize_region(payload.region)
        from_n = v1_params.normalize_date(payload.from_)
        to_n = v1_params.normalize_date(payload.to)
        province_n = await v1_params.normalize_province(session, payload.province)
        venue_type_n = await v1_params.normalize_venue_type(session, payload.venue_type)
        granularity_n = v1_params.normalize_granularity(payload.granularity)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        check_metric(identity, metric_n)
        if view_n == "breakdown":
            check_breakdown(identity, by_n)
        if venue_type_n:
            check_breakdown(identity, "venue_type")
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    params = {
        "view": view_n, "metric": metric_n, "by": by_n,
        "split_by": split_by_n, "to": to_n,
        "region": region_n, "province": province_n,
        "venue_type": venue_type_n, "granularity": granularity_n,
    }
    if from_n is not None:
        params["from"] = from_n
    try:
        # Email nhận file: client gửi thì dùng, không gửi thì dùng email
        # của chính identity (lead/user đã xác thực) — nếu không job xong
        # sẽ không có email nào được gửi dù response hứa "gửi qua email".
        job_id = await exports.create_job(
            session, identity, kind_n, fmt_n, params,
            payload.email or identity.email,
        )
    except exports.QuotaError as exc:
        return _error(429, "EXPORT_QUOTA", str(exc))
    await _log_access(identity, "POST /v1/exports", {**params, "kind": kind_n})
    return {"job_id": job_id, "status": "pending",
            "message": "Job đã nhận — file sẽ gửi qua email khi xong."}


@router.get("/v1/exports/{job_id}")
async def get_export_job(
    job_id: int,
    request: Request,
    session: AsyncSession = Depends(db.get_app_session),
):
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    try:
        job_id = v1_params.normalize_job_id(job_id)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    row = await export_jobs_repo.get_by_id(session, job_id)
    if row is None or row["owner_key"] != identity.owner_key:
        # 404 thay vì 403 để không lộ job của người khác có tồn tại không.
        return _error(404, "EXPORT_NOT_FOUND", "Không tìm thấy job xuất file này.")
    return exports.job_public(row)


@router.get("/v1/exports/{job_id}/download")
async def download_export(
    job_id: int,
    token: str = Query("", max_length=v1_params.MAX_DOWNLOAD_TOKEN_LEN),
):
    try:
        job_id = v1_params.normalize_job_id(job_id)
        token = v1_params.normalize_download_token(token)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    verified = exports.verify_token(token)
    if verified != job_id:
        return _error(403, "FORBIDDEN", "Link tải không hợp lệ hoặc đã hết hạn.")
    session = db.connect()
    try:
        row = await export_jobs_repo.get_done_by_id(session, job_id)
        if row is None or not row["file_path"]:
            return _error(404, "EXPORT_NOT_FOUND", "File chưa sẵn sàng hoặc không tồn tại.")
        path = (Path(config.EXPORTS_DIR) / row["file_path"]).resolve()
        base = Path(config.EXPORTS_DIR).resolve()
        if base not in path.parents and path != base:
            return _error(403, "FORBIDDEN", "Đường dẫn file không hợp lệ.")
        if not path.exists():
            return _error(404, "EXPORT_NOT_FOUND", "File không còn trên đĩa.")
        return FileResponse(path, filename=row["file_name"] or path.name)
    finally:
        await session.close()


@router.get("/v1/etl/status")
async def get_etl_status(session: AsyncSession = Depends(db.get_app_session)):
    """Trạng thái dữ liệu (suy ra từ Postgres; BE không còn ETL/etl_runs)."""
    try:
        return await acm_read_repo.etl_status_payload(session)
    except (sqlalchemy.exc.DBAPIError, sqlalchemy.exc.TimeoutError) as exc:
        return _error(503, "DATA_NOT_READY", f"DB không khả dụng: {exc}")


@router.get("/v1/culture-points")
async def get_culture_points(
    request: Request,
    region: str | None = Query(None),
    province: str | None = Query(None),
    culture_type: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    """Điểm văn hóa công khai từ Wikidata (CC0) — mở cho guest như views.

    Nguồn: bảng culture_points (sync 1 lần/tuần từ
    query.wikidata.org/sparql, xem docs/culture-points-wikidata.md).
    TRẢ TỌA ĐỘ THÔ: di tích/bảo tàng/đình làng là địa điểm công khai
    (tọa độ vốn công khai trên Wikidata) — khác quy tắc hexes (dữ liệu
    địa điểm kinh doanh, không trả tọa độ thô).
    """
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        region_n = v1_params.normalize_region(region)
        province_n = await v1_params.normalize_province(session, province)
        type_n = v1_params.normalize_culture_type(culture_type)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        return await _cached_or_query(
            identity,
            "culture-points",
            v1_params.cache_params(
                region=region_n, province=province_n, culture_type=type_n
            ),
            lambda: queries.culture_points(
                session, region_n, province_n, type_n
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))


@router.get("/v1/transport-points")
async def get_transport_points(
    request: Request,
    region: str | None = Query(None),
    province: str | None = Query(None),
    type: str | None = Query(None),
    session: AsyncSession = Depends(db.get_app_session),
):
    """Điểm giao thông công khai từ OpenStreetMap (ODbL) — mở cho guest.

    Nguồn: bảng transport_points (sync 1 lần/tuần từ Overpass API,
    xem docs/transport-points-osm.md). type = airport|port|
    railway_station|metro_station|bus_rest (priority 5->1 trong
    response); province nhận mã ACM hoặc tên tỉnh app; region
    Bac|Trung|Nam. Attribution OSM bắt buộc trong response.
    """
    try:
        identity = await _identity(request, session)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = await _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        region_n = v1_params.normalize_region(region)
        province_code_n, province_name_n = (
            await v1_params.normalize_province_filter(session, province)
        )
        type_n = v1_params.normalize_transport_type(type)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        return await _cached_or_query(
            identity,
            "transport-points",
            v1_params.cache_params(
                region=region_n,
                province_code=province_code_n,
                province_name=province_name_n,
                type=type_n,
            ),
            lambda: queries.transport_points(
                session, region_n, province_code_n, province_name_n, type_n
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
