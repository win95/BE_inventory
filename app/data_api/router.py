"""Router Data API /v1/* (BE 31-38, Docs §8.3).

Thứ tự xử lý bắt buộc ở mọi endpoint (khung §0.2):
1. Xác thực tầng từ token ở server (tiers.resolve_identity) — 401 khi
   token sai; không header = guest. KHÔNG có param `tier=` nào được tin.
2. Rate limit theo danh tính (khách theo IP, lead theo lead_id, tài khoản
   theo email) — 429.
3. Kiểm tra quyền ở server TRƯỚC KHI truy vấn (tiers.check_*) — 403 + log.
4. Cache trong tiến trình (GET) rồi mới truy vấn.

Định dạng lỗi thống nhất như toàn backend:
{"error": {"code": "...", "message": "..."}}.
"""

from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import access_log, config, db, rate_limit
from ..repositories import facts_repo
from . import cache, exports, policy, queries
from . import params as v1_params
from .tiers import (
    ForbiddenError,
    Identity,
    InvalidTokenError,
    check_breakdown,
    check_hex_res,
    check_hex_res_scope,
    check_metric,
    deny,
    resolve_identity,
)

router = APIRouter()


def _param_error(exc: v1_params.ParamValidationError) -> JSONResponse:
    return _error(400, exc.code, exc.message)


def _validation_fields(exc: RequestValidationError) -> list[dict]:
    """Trích field + reason — không echo raw input (tránh leak / key cache)."""
    out: list[dict] = []
    for err in exc.errors():
        loc = [str(x) for x in err.get("loc", ()) if x not in ("body", "query")]
        out.append({
            "field": ".".join(loc) if loc else "request",
            "reason": str(err.get("type", "value_error")),
        })
    return out


async def handle_request_validation(
    request: Request, exc: RequestValidationError,
) -> JSONResponse:
    if not request.url.path.startswith(("/v1", "/api")):
        return await request_validation_exception_handler(request, exc)
    return _error(
        422,
        "VALIDATION_ERROR",
        "Tham số không hợp lệ.",
        {"fields": _validation_fields(exc)},
    )


async def handle_param_validation(
    _request: Request, exc: v1_params.ParamValidationError,
) -> JSONResponse:
    return _param_error(exc)


def _error(status: int, code: str, message: str, details: dict | None = None):
    body: dict = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def _identity(request: Request, conn: db.PgConnection) -> Identity:
    try:
        return resolve_identity(request, conn)
    except InvalidTokenError as exc:
        raise _Unauthorized(str(exc)) from exc


class _Unauthorized(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _rate_limit(request: Request, identity: Identity) -> JSONResponse | None:
    if identity.tier == "guest":
        key = "v1:ip:" + rate_limit.client_ip(request)
    else:
        key = "v1:" + identity.rate_key
    if rate_limit.limited(key, config.DATA_API_RATE_LIMIT_PER_MINUTE):
        return _error(429, "RATE_LIMITED", "Gửi quá nhanh, thử lại sau 1 phút.")
    return None


def _log_access(identity: Identity, endpoint: str, params: dict) -> None:
    """Ghi lịch sử truy cập Data API (BE 41) — chỉ lead/user có email.
    Endpoint lưu dạng đường dẫn (/v1/snapshot) cho lịch sử đọc được;
    tên nội bộ ("snapshot") chỉ dùng làm cache key, không đổi.
    Best-effort: lỗi ghi log không được làm hỏng response."""
    if identity.tier in ("lead", "account") and identity.email:
        path = endpoint if endpoint.startswith("/") else f"/v1/{endpoint}"
        access_log.log_data_access(
            identity.email, identity.lead_id, path, params
        )


def _cache_scope(identity: Identity) -> str:
    """Phần "phạm vi" của cache key. Lead+Khu vực/Ngành có kết quả lọc theo
    danh tính (vd hexes res 8 chỉ trong identity.regions) — key chỉ theo
    tầng sẽ trả kết quả khu vực của lead A cho lead B."""
    if identity.tier != "lead":
        return identity.tier
    regions = ",".join(sorted(identity.regions))
    return f"lead[r={regions};i={identity.industry or ''}]"


def _cached_or_query(
    identity: Identity, endpoint: str, params: dict, query_fn,
):
    key = cache.make_key(_cache_scope(identity), endpoint, params)
    cached = cache.get(key)
    if cached is not None:
        _log_access(identity, endpoint, params)
        return cached
    result = query_fn()
    cache.set(key, result, identity.tier)
    _log_access(identity, endpoint, params)
    return result


@router.get("/v1/meta")
def get_meta(
    request: Request,
    locale: str = Query("vi"),
    conn: db.PgConnection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        locale_n = v1_params.normalize_locale(locale)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    try:
        return _cached_or_query(
            identity,
            "meta",
            v1_params.cache_params(locale=locale_n),
            lambda: queries.meta(conn, locale_n),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))


@router.get("/v1/snapshot")
def get_snapshot(
    request: Request,
    days: int = Query(7, ge=1, le=366),
    conn: db.PgConnection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        days_n = v1_params.normalize_snapshot_days(days)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    # Như timeseries/breakdown: kiểm tra quyền từng metric trả về.
    # Khách vẫn xem connections/venues/partners — chỉ ẩn views.
    # Kiểm tra lặng (policy.metric_allowed, không log): snapshot của
    # guest là request thường, ghi [DATA_API_DENY] mỗi lần sẽ ồn log.
    show_views = policy.metric_allowed(identity.tier, "views")
    try:
        return _cached_or_query(
            identity,
            "snapshot",
            v1_params.cache_params(days=days_n),
            # show_views chỉ phụ thuộc tầng; cache scope đã tách theo
            # tầng (guest / lead[...] / account) nên bản cache không
            # lẫn views giữa các tầng.
            lambda: queries.snapshot(conn, identity, days_n, include_views=show_views),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))


@router.get("/v1/timeseries")
def get_timeseries(
    request: Request,
    metric: str = Query("connections"),
    from_: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    region: str | None = Query(None),
    province: str | None = Query(None),
    venue_type: str | None = Query(None),
    granularity: str = Query("day"),
    conn: db.PgConnection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        metric_n = v1_params.normalize_metric(metric)
        granularity_n = v1_params.normalize_granularity(granularity)
        region_n = v1_params.normalize_region(region)
        from_n = v1_params.normalize_date(from_)
        to_n = v1_params.normalize_date(to)
        province_n = v1_params.normalize_province(conn, province)
        venue_type_n = v1_params.normalize_venue_type(conn, venue_type)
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
        granularity=granularity_n,
    )
    if from_n is not None:
        cache_p["from"] = from_n
    try:
        return _cached_or_query(
            identity, "timeseries", cache_p,
            lambda: queries.timeseries(
                conn, identity, metric_n, from_n, to_n, region_n,
                province_n, venue_type_n, granularity_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.get("/v1/breakdown")
def get_breakdown(
    request: Request,
    metric: str = Query("connections"),
    by: str = Query("venue_type"),
    split_by: str | None = Query(None),
    from_: str | None = Query(None, alias="from"),
    to: str | None = Query(None),
    region: str | None = Query(None),
    province: str | None = Query(None),
    venue_type: str | None = Query(None),
    conn: db.PgConnection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        metric_n = v1_params.normalize_metric(metric)
        by_n = v1_params.normalize_dimension("by", by)
        split_by_n = v1_params.normalize_optional_dimension("split_by", split_by)
        region_n = v1_params.normalize_region(region)
        from_n = v1_params.normalize_date(from_)
        to_n = v1_params.normalize_date(to)
        province_n = v1_params.normalize_province(conn, province)
        venue_type_n = v1_params.normalize_venue_type(conn, venue_type)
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
    )
    if from_n is not None:
        cache_p["from"] = from_n
    try:
        return _cached_or_query(
            identity, "breakdown", cache_p,
            lambda: queries.breakdown(
                conn, identity, metric_n, by_n, split_by_n, from_n, to_n,
                region_n, province_n, venue_type_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


@router.get("/v1/hexes")
def get_hexes(
    request: Request,
    res: int | None = Query(None),
    bbox: str | None = Query(None),
    province: str | None = Query(None),
    region: str | None = Query(None),
    date: str | None = Query(None),
    conn: db.PgConnection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        res_n = v1_params.normalize_res(res)
        region_n = v1_params.normalize_region(region)
        date_n = v1_params.normalize_date(date)
        province_n = v1_params.normalize_province(conn, province)
        bbox_tuple = v1_params.parse_bbox(bbox)
        bbox_key = v1_params.bbox_cache_string(bbox_tuple)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    if res_n is not None:
        try:
            check_hex_res(identity, res_n)
            # Tài khoản "Như lúc đã mở": res 8 cần khoanh vùng
            # (region/province) — luật ở policy, xem tiers.check_hex_res_scope.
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
    )
    try:
        return _cached_or_query(
            identity, "hexes", cache_p,
            lambda: queries.hexes(
                conn, identity, res_n, bbox_tuple, province_n, region_n, date_n,
            ),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))
    except ValueError as exc:
        return _error(400, "INVALID_PARAM", str(exc))


class ExportRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    format: str = "xlsx"
    kind: str = "data"
    metric: str = "connections"
    view: str = "breakdown"
    by: str = "venue_type"
    split_by: str | None = None
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    region: str | None = None
    province: str | None = None
    venue_type: str | None = None
    granularity: str = "day"
    email: str | None = None


@router.post("/v1/exports", status_code=201)
def post_export(
    payload: ExportRequest,
    request: Request,
    conn: db.PgConnection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    if identity.tier == "guest":
        deny("export_guest", tier="guest")
        return _error(403, "FORBIDDEN", "Khách không được xuất file — cần xác thực lead.")
    limited = _rate_limit(request, identity)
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
        province_n = v1_params.normalize_province(conn, payload.province)
        venue_type_n = v1_params.normalize_venue_type(conn, payload.venue_type)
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
        job_id = exports.create_job(
            conn, identity, kind_n, fmt_n, params,
            payload.email or identity.email,
        )
    except exports.QuotaError as exc:
        return _error(429, "EXPORT_QUOTA", str(exc))
    _log_access(identity, "POST /v1/exports", {**params, "kind": kind_n})
    return {"job_id": job_id, "status": "pending",
            "message": "Job đã nhận — file sẽ gửi qua email khi xong."}


@router.get("/v1/exports/{job_id}")
def get_export_job(
    job_id: int,
    request: Request,
    conn: db.PgConnection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    try:
        job_id = v1_params.normalize_job_id(job_id)
    except v1_params.ParamValidationError as exc:
        return _param_error(exc)
    row = conn.execute("SELECT * FROM export_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None or row["owner_key"] != identity.owner_key:
        # 404 thay vì 403 để không lộ job của người khác có tồn tại không.
        return _error(404, "EXPORT_NOT_FOUND", "Không tìm thấy job xuất file này.")
    return exports.job_public(row)


@router.get("/v1/exports/{job_id}/download")
def download_export(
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
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT * FROM export_jobs WHERE id = ? AND status = 'done'", (job_id,)
        ).fetchone()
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
        conn.close()


def register_exception_handlers(app) -> None:
    """Gắn handler lỗi /v1 vào FastAPI app (APIRouter không có exception_handler)."""
    app.add_exception_handler(RequestValidationError, handle_request_validation)
    app.add_exception_handler(v1_params.ParamValidationError, handle_param_validation)


@router.get("/v1/etl/status")
def get_etl_status(conn: db.PgConnection = Depends(db.get_conn)):
    """Trạng thái dữ liệu (suy ra từ Postgres; BE không còn ETL/etl_runs)."""
    return facts_repo.etl_status_payload(conn.session)
