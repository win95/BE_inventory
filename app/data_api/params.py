"""Chuẩn hóa + whitelist tham số /v1/* trước khi cache key / truy vấn."""

from __future__ import annotations

import calendar
import datetime
import re

from sqlalchemy.ext.asyncio import AsyncSession

from ..core.exceptions import ParamValidationError
from ..permissions import policy
from ..repositories import acm_read_repo, dims_repo
from ..repositories import provinces as provinces_repo
from ..utils.fold import norm
from .category_groups import RAW_CATEGORIES, resolve_category_group

# Re-export để router bắt params.ParamValidationError như cũ (class gốc ở core).
__all__ = ["ParamValidationError"]

LOCALES = frozenset({"vi", "en"})
REGIONS = frozenset({"Bac", "Trung", "Nam"})
GRANULARITIES = frozenset({"day", "week", "month"})
RES_VALUES = frozenset({7, 8})
EXPORT_FORMATS = frozenset({"csv", "xlsx", "pdf"})
EXPORT_KINDS = frozenset({"data", "report"})
EXPORT_VIEWS = frozenset({"breakdown", "timeseries"})
CULTURE_TYPES = frozenset(
    {"heritage", "museum", "craft_village", "festival", "community"}
)
# Slug transport (priority mapping DATA ở services/transport_sync.py).
TRANSPORT_TYPES = frozenset(
    {"airport", "port", "railway_station", "metro_station", "bus_rest"}
)

_MAX_STR = 64
_MAX_BBOX_LEN = 80
MAX_DOWNLOAD_TOKEN_LEN = 256
_MAX_TOKEN_LEN = MAX_DOWNLOAD_TOKEN_LEN
_BBOX_RE = re.compile(
    r"^-?\d{1,3}(\.\d{1,8})?,-?\d{1,2}(\.\d{1,8})?,"
    r"-?\d{1,3}(\.\d{1,8})?,-?\d{1,2}(\.\d{1,8})?$"
)


def _check_len(value: str, field: str) -> str:
    value = value.strip()
    if not value or len(value) > _MAX_STR:
        raise ParamValidationError(
            "INVALID_PARAM",
            f"{field} không hợp lệ (độ dài 1–{_MAX_STR}).",
        )
    return value


def normalize_locale(locale: str) -> str:
    loc = (locale or "vi").strip().lower()
    if loc not in LOCALES:
        raise ParamValidationError("INVALID_LOCALE", "locale chỉ nhận vi|en.")
    return loc


def normalize_metric(metric: str) -> str:
    m = _check_len(metric or "connections", "metric")
    if m not in policy.METRIC_MIN_TIER:
        raise ParamValidationError("INVALID_METRIC", f"metric không hỗ trợ: {m}.")
    if m in policy.DERIVED_METRICS:
        # Có trong METRIC_MIN_TIER/meta nhưng không có SQL tổng hợp trực
        # tiếp — từ chối 400 ở đây thay vì KeyError -> 500 ở tầng query.
        raise ParamValidationError(
            "INVALID_METRIC",
            f"metric '{m}' là chỉ số dẫn xuất, không truy vấn trực tiếp được.",
        )
    return m


def normalize_dimension(name: str, value: str) -> str:
    v = _check_len(value, name)
    if v not in policy.BREAKDOWN_MIN_TIER:
        raise ParamValidationError("INVALID_DIMENSION", f"{name} không hỗ trợ: {v}.")
    return v


def normalize_optional_dimension(name: str, value: str | None) -> str | None:
    if value is None:
        return None
    return normalize_dimension(name, value)


def normalize_region(region: str | None) -> str | None:
    if region is None:
        return None
    r = region.strip()
    if r not in REGIONS:
        raise ParamValidationError("INVALID_REGION", "region chỉ nhận Bac|Trung|Nam.")
    return r


def normalize_culture_type(culture_type: str | None) -> str | None:
    """culture_type cho /v1/culture-points: 1 trong 5 slug (None = tất cả)."""
    if culture_type is None or not str(culture_type).strip():
        return None
    t = str(culture_type).strip()
    if t not in CULTURE_TYPES:
        raise ParamValidationError(
            "INVALID_CULTURE_TYPE",
            "culture_type chỉ nhận heritage|museum|craft_village|festival|community.",
        )
    return t


def normalize_transport_type(transport_type: str | None) -> str | None:
    """type cho /v1/transport-points: 1 trong 5 slug (None = tất cả)."""
    if transport_type is None or not str(transport_type).strip():
        return None
    t = str(transport_type).strip()
    if t not in TRANSPORT_TYPES:
        raise ParamValidationError(
            "INVALID_TRANSPORT_TYPE",
            "type chỉ nhận airport|port|railway_station|metro_station|bus_rest.",
        )
    return t


def normalize_granularity(granularity: str) -> str:
    g = (granularity or "day").strip().lower()
    if g not in GRANULARITIES:
        raise ParamValidationError(
            "INVALID_GRANULARITY",
            "granularity chỉ nhận day|week|month.",
        )
    return g


def normalize_date(value: str | None, *, required: bool = False) -> str | None:
    if value is None or not str(value).strip():
        if required:
            raise ParamValidationError("INVALID_DATE", "Ngày phải dạng YYYY-MM-DD.")
        return None
    raw = str(value).strip()
    if len(raw) > 10:
        raise ParamValidationError("INVALID_DATE", "Ngày phải dạng YYYY-MM-DD.")
    try:
        return datetime.date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise ParamValidationError("INVALID_DATE", "Ngày phải dạng YYYY-MM-DD.") from exc


_ACM_NAME_PREFIXES = ("thanhpho", "tinh")


def _strip_acm_prefix(name: str) -> str:
    """Bỏ tiền tố hành chính (Thành phố/Tỉnh) khỏi tên tỉnh ACM."""
    folded = norm(name)
    for prefix in _ACM_NAME_PREFIXES:
        if folded.startswith(prefix):
            return folded[len(prefix):]
    return folded


async def _code_for_province_name(session: AsyncSession, app_name: str) -> str | None:
    """Map tên tỉnh app ("Ha Noi", "Ho Chi Minh") -> mã tỉnh ACM"""
    want = norm(app_name)
    for row in await acm_read_repo.list_province_code_names(session):
        if norm(row["province_name"]) == want:
            return row["province_code"]
        if _strip_acm_prefix(row["province_name"]) == want:
            return row["province_code"]
    return None


async def normalize_province(session: AsyncSession, province: str | None) -> str | None:
    """Chuẩn hóa filter tỉnh, TRẢ VỀ MÃ TỈNH (province_code của ACM)."""
    if province is None or not str(province).strip():
        return None
    raw = str(province).strip()
    if len(raw) > _MAX_STR:
        raise ParamValidationError("INVALID_PROVINCE", "province không hợp lệ.")
    # 1. Mã tỉnh ACM (đường chính — FE gửi mã).
    if await acm_read_repo.province_code_exists(session, raw):
        return raw
    # 2. Tên tỉnh app -> mã ACM (giữ tương thích tên cũ).
    app_name = None
    if await provinces_repo.exists(session, raw):
        app_name = raw
    else:
        app_name = await provinces_repo.resolve_province(session, raw)
    if app_name:
        code = await _code_for_province_name(session, app_name)
        if code:
            return code
    raise ParamValidationError("INVALID_PROVINCE", "province không hợp lệ.")


async def normalize_province_filter(
    session: AsyncSession, province: str | None
) -> tuple[str | None, str | None]:
    """Filter tỉnh cho transport-points: trả (mã ACM, tên tỉnh app).

    Khác normalize_province (chỉ mã, ACM chưa sync thì tên tỉnh bị
    400): ở đây tên tỉnh app/alias luôn hợp lệ — mã ACM kèm theo khi
    resolve được, không thì lọc theo tên (dòng sync trước khi ACM có
    dữ liệu có province_code NULL nhưng province có tên). Mã ACM
    thuần trả (mã, None), query tự resolve tên từ mã.
    """
    if province is None or not str(province).strip():
        return None, None
    raw = str(province).strip()
    if len(raw) > _MAX_STR:
        raise ParamValidationError("INVALID_PROVINCE", "province không hợp lệ.")
    if await acm_read_repo.province_code_exists(session, raw):
        return raw, None
    app_name = None
    if await provinces_repo.exists(session, raw):
        app_name = raw
    else:
        app_name = await provinces_repo.resolve_province(session, raw)
    if app_name:
        return await _code_for_province_name(session, app_name), app_name
    raise ParamValidationError("INVALID_PROVINCE", "province không hợp lệ.")


async def normalize_venue_type(session: AsyncSession, venue_type: str | None) -> str | None:
    if venue_type is None or not str(venue_type).strip():
        return None
    raw = _check_len(venue_type, "venue_type")
    # Nhóm Figma (code/nhãn) và category thô ACM đã biết: hợp lệ trực tiếp.
    group = resolve_category_group(raw)
    if group is not None:
        return group
    if raw in RAW_CATEGORIES:
        return raw
    # Check membership trên superset list_venue_types (qua exists) — không đổi hành vi.
    if not await dims_repo.venue_type_exists(session, raw):
        raise ParamValidationError("INVALID_VENUE_TYPE", "venue_type không hợp lệ.")
    return raw


def normalize_res(res: int | None) -> int | None:
    if res is None:
        return None
    if res not in RES_VALUES:
        raise ParamValidationError("INVALID_RES", "res chỉ nhận 7 hoặc 8 (bỏ trống = theo tỉnh).")
    return res


def parse_bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    if bbox is None or not str(bbox).strip():
        return None
    raw = str(bbox).strip()
    if len(raw) > _MAX_BBOX_LEN or not _BBOX_RE.match(raw):
        raise ParamValidationError(
            "INVALID_BBOX",
            "bbox dạng minLng,minLat,maxLng,maxLat.",
        )
    try:
        parts = [float(x) for x in raw.split(",")]
    except ValueError as exc:
        raise ParamValidationError(
            "INVALID_BBOX",
            "bbox dạng minLng,minLat,maxLng,maxLat.",
        ) from exc
    if len(parts) != 4:
        raise ParamValidationError(
            "INVALID_BBOX",
            "bbox dạng minLng,minLat,maxLng,maxLat.",
        )
    return tuple(round(x, 6) for x in parts)  # type: ignore[return-value]


def bbox_cache_string(bbox: tuple[float, float, float, float] | None) -> str | None:
    if bbox is None:
        return None
    return ",".join(f"{x:.6f}" for x in bbox)


def normalize_window_days(window_days: int) -> int:
    """Cửa sổ top đối tác (B3): chỉ khung đã sync D7/D30/D90/D365."""
    if window_days not in policy.WINDOW_DAYS:
        raise ParamValidationError(
            "INVALID_PARAM", "window_days chỉ nhận 7|30|90|365."
        )
    return window_days


def normalize_snapshot_days(days: int) -> int:
    if days < 1:
        raise ParamValidationError("INVALID_PARAM", "days phải >= 1.")
    if days > 366:
        raise ParamValidationError("INVALID_PARAM", "days tối đa 366.")
    return days


def normalize_export_format(fmt: str) -> str:
    f = (fmt or "xlsx").strip().lower()
    if f not in EXPORT_FORMATS:
        raise ParamValidationError("INVALID_FORMAT", "format chỉ nhận csv|xlsx|pdf.")
    return f


def normalize_export_kind(kind: str) -> str:
    k = (kind or "data").strip().lower()
    if k not in EXPORT_KINDS:
        raise ParamValidationError("INVALID_KIND", "kind chỉ nhận data|report.")
    return k


def normalize_export_view(view: str) -> str:
    v = (view or "breakdown").strip().lower()
    if v not in EXPORT_VIEWS:
        raise ParamValidationError("INVALID_VIEW", "view chỉ nhận breakdown|timeseries.")
    return v


def normalize_download_token(token: str) -> str:
    t = (token or "").strip()
    if len(t) > _MAX_TOKEN_LEN:
        raise ParamValidationError("INVALID_PARAM", "token quá dài.")
    if t and not re.fullmatch(r"[A-Za-z0-9_\-\.=]+", t):
        raise ParamValidationError("INVALID_PARAM", "token không hợp lệ.")
    return t


def normalize_job_id(job_id: int) -> int:
    if job_id < 1 or job_id > 2_147_483_647:
        raise ParamValidationError("INVALID_PARAM", "job_id không hợp lệ.")
    return job_id


def cache_params(**kwargs) -> dict:
    """Dict chỉ gồm giá trị đã chuẩn hóa (None bỏ qua khi make_key)."""
    return {k: v for k, v in kwargs.items() if v is not None}

_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def normalize_month(month: str | None) -> str | None:
    """month=YYYY-MM cho filter tháng của toolbar (service call)."""
    if month is None or not str(month).strip():
        return None
    raw = str(month).strip()
    if not _MONTH_RE.match(raw):
        raise ParamValidationError("INVALID_MONTH", "month phải dạng YYYY-MM.")
    return raw


def month_bounds(month: str) -> tuple[str, str]:
    """month YYYY-MM -> (ngày đầu tháng, ngày cuối tháng) ISO (service call)."""
    year, mon = int(month[:4]), int(month[5:7])
    last = calendar.monthrange(year, mon)[1]
    return f"{month}-01", f"{month}-{last:02d}"


def merge_category(venue_type: str | None, category: str | None) -> str | None:
    """category là alias của venue_type; gửi cả hai mà khác nhau thì 400 (service call)."""
    if venue_type is not None and category is not None and venue_type != category:
        raise ParamValidationError(
            "INVALID_PARAM", "venue_type và category phải giống nhau nếu gửi cả hai."
        )
    return venue_type if venue_type is not None else category
