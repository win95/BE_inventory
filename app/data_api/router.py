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

import sqlite3
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import access_log, config, db, rate_limit
from . import cache, exports, policy, queries
from .etl import etl_status
from .tiers import (
    ForbiddenError,
    Identity,
    InvalidTokenError,
    check_breakdown,
    check_hex_res,
    check_metric,
    deny,
    resolve_identity,
)

router = APIRouter()


def _error(status: int, code: str, message: str, details: dict | None = None):
    body: dict = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def _identity(request: Request, conn: sqlite3.Connection) -> Identity:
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
            identity.email, identity.user_id, identity.lead_id, path, params
        )


def _cached_or_query(
    identity: Identity, endpoint: str, params: dict, query_fn,
):
    key = cache.make_key(identity.tier, endpoint, params)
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
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        return _cached_or_query(
            identity, "meta", {"locale": locale},
            lambda: queries.meta(conn, locale),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))


@router.get("/v1/snapshot")
def get_snapshot(
    request: Request,
    days: int = Query(7, ge=1, le=366),
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    try:
        return _cached_or_query(
            identity, "snapshot", {"days": days},
            lambda: queries.snapshot(conn, identity, days),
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
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    if metric not in policy.METRIC_MIN_TIER:
        return _error(400, "INVALID_METRIC", f"metric không hỗ trợ: {metric}.")
    if granularity not in ("day", "week", "month"):
        return _error(400, "INVALID_GRANULARITY", "granularity chỉ nhận day|week|month.")
    try:
        check_metric(identity, metric)
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    if region and region not in ("Bac", "Trung", "Nam"):
        return _error(400, "INVALID_REGION", "region chỉ nhận Bac|Trung|Nam.")
    params = {"metric": metric, "from": from_, "to": to, "region": region,
              "province": province, "venue_type": venue_type, "granularity": granularity}
    try:
        return _cached_or_query(
            identity, "timeseries", params,
            lambda: queries.timeseries(
                conn, identity, metric, from_, to, region, province, venue_type, granularity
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
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    if metric not in policy.METRIC_MIN_TIER:
        return _error(400, "INVALID_METRIC", f"metric không hỗ trợ: {metric}.")
    if by not in policy.BREAKDOWN_MIN_TIER:
        return _error(400, "INVALID_DIMENSION", f"by không hỗ trợ: {by}.")
    if split_by is not None and split_by not in policy.BREAKDOWN_MIN_TIER:
        return _error(400, "INVALID_DIMENSION", f"split_by không hỗ trợ: {split_by}.")
    try:
        check_metric(identity, metric)
        check_breakdown(identity, by)
        if split_by:
            check_breakdown(identity, split_by)
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    if region and region not in ("Bac", "Trung", "Nam"):
        return _error(400, "INVALID_REGION", "region chỉ nhận Bac|Trung|Nam.")
    params = {"metric": metric, "by": by, "split_by": split_by, "from": from_,
              "to": to, "region": region, "province": province, "venue_type": venue_type}
    try:
        return _cached_or_query(
            identity, "breakdown", params,
            lambda: queries.breakdown(
                conn, identity, metric, by, split_by, from_, to, region, province, venue_type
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
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    limited = _rate_limit(request, identity)
    if limited is not None:
        return limited
    if res is not None and res not in (7, 8):
        return _error(400, "INVALID_RES", "res chỉ nhận 7 hoặc 8 (bỏ trống = theo tỉnh).")
    if region and region not in ("Bac", "Trung", "Nam"):
        return _error(400, "INVALID_REGION", "region chỉ nhận Bac|Trung|Nam.")
    bbox_tuple = None
    if bbox:
        try:
            parts = [float(x) for x in bbox.split(",")]
            if len(parts) != 4:
                raise ValueError
            bbox_tuple = (parts[0], parts[1], parts[2], parts[3])
        except ValueError:
            return _error(400, "INVALID_BBOX", "bbox dạng minLng,minLat,maxLng,maxLat.")
    if res is not None:
        try:
            check_hex_res(identity, res)
        except ForbiddenError as exc:
            return _error(403, "FORBIDDEN", exc.message)
    if res == 8 and identity.tier == "account" and not region and not province:
        # Tài khoản "Như lúc đã mở": res 8 cần khoanh vùng (region/province).
        deny("hex_res8_no_scope", tier=identity.tier)
        return _error(
            403, "FORBIDDEN",
            "H3 res 8 cần tham số region hoặc province để khoanh vùng.",
        )
    if res == 8 and identity.tier == "lead" and identity.is_lead_region:
        # Lead+Khu vực: res 8 chỉ trong khu vực đã chọn — lọc ở tầng query.
        pass
    params = {"res": res, "bbox": bbox, "province": province, "region": region, "date": date}
    try:
        return _cached_or_query(
            identity, "hexes", params,
            lambda: queries.hexes(conn, identity, res, bbox_tuple, province, region, date),
        )
    except queries.NoDataError as exc:
        return _error(503, "DATA_NOT_READY", str(exc))


@router.get("/v1/etl/status")
def get_etl_status(conn: sqlite3.Connection = Depends(db.get_conn)):
    return etl_status(conn)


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
    conn: sqlite3.Connection = Depends(db.get_conn),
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
    if payload.format not in ("csv", "xlsx", "pdf"):
        return _error(400, "INVALID_FORMAT", "format chỉ nhận csv|xlsx|pdf.")
    if payload.kind not in ("data", "report"):
        return _error(400, "INVALID_KIND", "kind chỉ nhận data|report.")
    if payload.metric not in policy.METRIC_MIN_TIER:
        return _error(400, "INVALID_METRIC", f"metric không hỗ trợ: {payload.metric}.")
    if payload.view not in ("breakdown", "timeseries"):
        return _error(400, "INVALID_VIEW", "view chỉ nhận breakdown|timeseries.")
    try:
        check_metric(identity, payload.metric)
        if payload.view == "breakdown":
            check_breakdown(identity, payload.by)
    except ForbiddenError as exc:
        return _error(403, "FORBIDDEN", exc.message)
    params = {
        "view": payload.view, "metric": payload.metric, "by": payload.by,
        "split_by": payload.split_by, "from": payload.from_, "to": payload.to,
        "region": payload.region, "province": payload.province,
        "venue_type": payload.venue_type, "granularity": payload.granularity,
    }
    try:
        # Email nhận file: client gửi thì dùng, không gửi thì dùng email
        # của chính identity (lead/user đã xác thực) — nếu không job xong
        # sẽ không có email nào được gửi dù response hứa "gửi qua email".
        job_id = exports.create_job(
            conn, identity, payload.kind, payload.format, params,
            payload.email or identity.email,
        )
    except exports.QuotaError as exc:
        return _error(429, "EXPORT_QUOTA", str(exc))
    _log_access(identity, "POST /v1/exports", {**params, "kind": payload.kind})
    return {"job_id": job_id, "status": "pending",
            "message": "Job đã nhận — file sẽ gửi qua email khi xong."}


@router.get("/v1/exports/{job_id}")
def get_export_job(
    job_id: int,
    request: Request,
    conn: sqlite3.Connection = Depends(db.get_conn),
):
    try:
        identity = _identity(request, conn)
    except _Unauthorized as exc:
        return _error(401, "INVALID_TOKEN", exc.message)
    row = conn.execute("SELECT * FROM export_jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None or row["owner_key"] != identity.owner_key:
        # 404 thay vì 403 để không lộ job của người khác có tồn tại không.
        return _error(404, "EXPORT_NOT_FOUND", "Không tìm thấy job xuất file này.")
    return exports.job_public(row)


@router.get("/v1/exports/{job_id}/download")
def download_export(job_id: int, token: str = Query("")):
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
