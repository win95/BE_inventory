"""Đồng bộ Transport Points từ OpenStreetMap (ODbL) -> App DB.

Nguồn: Overpass API https://overpass-api.de/api/interpreter (không
key, xem docs/transport-points-osm.md). /v1/transport-points chỉ đọc
bảng ``transport_points`` nên Overpass chết vẫn phục vụ dữ liệu đã
sync. Bảng riêng chỉ chứa dữ liệu OSM để phạm vi share-alike ODbL
(derivative database) gọn trong bảng này; attribution bắt buộc
"© OpenStreetMap contributors" ở mọi response.

1 query Overpass/tuần (fair-use: sync tuần 1 query vài trăm KB nằm
sâu dưới giới hạn 10.000 query/ngày), ``out center tags`` lấy tâm
cho way/relation, trong area ISO3166-1=VN:

- airport (priority 5): aeroway=aerodrome
- port (4): industrial=port | landuse=harbour | harbour=yes
- railway_station (3): railway=station
- metro_station (2): station=subway
- bus_rest (1): amenity=bus_station | highway=rest_area|services
  (bến xe + trạm dừng nghỉ gộp 1 loại theo chốt contract với FE)

Priority mapping là DATA ở TRANSPORT_PRIORITY dưới đây (1 nơi duy
nhất; endpoint trả cột priority đã lưu, không suy lại).

Phân loại element đa tag theo độ đặc thù, 1 element = 1 dòng, không
nhân bản: airport > metro_station (station=subway đặc thù hơn
railway=station — ga metro thường mang cả 2 tag) > railway_station >
port > bus_rest.

Lọc bằng tag OSM kiểm chứng được, không bịa tiêu chí:
- Mọi loại: loại element mang tag trạng thái chưa/không còn hoạt
  động construction/proposed/disused/abandoned/demolished/razed/
  closed (giá trị khác no/false). Tag tiền tố kiểu
  construction:station=subway KHÔNG loại: element vẫn có tag chính
  không tiền tố (vd ga Giáp Bát railway=station thật + phần metro
  đang xây) — tag chính khẳng định tồn tại, phần tiền tố là phần
  phụ đang xây.
- Sân bay dân dụng: thêm loại military=* (vd military=airfield),
  usage=military, operator:type=military, access=private|no|
  military, aerodrome:type mà mọi token đều thuộc {military,
  private} (aerodrome:type=military/public như Cam Ranh là sân bay
  lưỡng dụng CÓ dân dụng nên GIỮ). Sân bay quân sự không mang tag
  nào trong các tag trên (vd Gia Lâm) vẫn lọt — giới hạn dữ liệu
  OSM, ghi rõ trong docs, không tự thêm danh sách tên cứng.
- Chỉ tọa độ trong khung VN lat 8–24, lng 102–110 (như culture;
  vd sân bay/âu tàu Trường Sa lng 111.92 bị loại bởi khung này).

Tên: ưu tiên name:vi rồi name. Thiếu tên: airport/port/
railway_station/metro_station bị loại (marker không tên ở loại ưu
tiên cao không có giá trị hiển thị); riêng bus_rest GIỮ với nhãn
loại hình generic "Bến xe" / "Trạm dừng nghỉ" (không bịa tên riêng)
vì phần lớn trạm nghỉ OSM không có tên (live 2026-12-12: rest_area
113/172, services 38/88, bus_station 117/531 thiếu tên) — bỏ hết sẽ
mất đa số loại này. Số bị loại/giữ không tên báo trong detail của
transport_sync_runs.

Dedupe: cùng type + tên chuẩn hóa (fold dấu) + tọa độ gần (bán kính
theo loại ở _DEDUPE_RADIUS_M) = 1 địa điểm (node ga + polygon nhà
ga, cảng industrial + harbour chồng nhau...). Giữ element nhiều tag
hơn, rồi way/relation hơn node. Hai ga cùng tên xa nhau (vd 2 tuyến
metro cùng tên ga) vẫn là 2 dòng.

Map tỉnh: point-in-polygon với seed ranh giới tỉnh
scripts/data/vietnam-provinces.json (131.150 byte, copy nguyên từ
FE public/data/vietnam-provinces.json — 63 polygon tỉnh cũ,
properties.province đã map 34 tỉnh 2025, nguồn GADM 4.1 theo comment
FE RadarMap.tsx; chỉ dùng phía server để gán tên tỉnh, không phục
vụ file qua API). Parse Polygon/MultiPolygon + holes bằng stdlib,
bbox prefilter. Không khớp polygon nào -> province NULL, vẫn hiện
toàn quốc, không gán nhầm. province_code (mã ACM) resolve best-
effort như culture (NULL khi ACM chưa sync).

Chu kỳ mirror CultureSyncWorker: 1 lần/tuần
(TRANSPORT_SYNC_INTERVAL_SECONDS), lần đầu trễ 900s, bỏ qua lần đầu
nếu lần ok gần nhất còn tươi; trigger tay POST
/v1/admin/sync/transport/run (202, chạy nền). Mỗi lần chạy: advisory
lock riêng -> 1 query Overpass -> parse/lọc/dedupe/map tỉnh ->
upsert + xóa stale trong 1 transaction -> ghi transport_sync_runs
-> nhả lock. Fetch/parse hỏng hoặc kết quả rỗng (0 dòng sau lọc)
thì GIỮ nguyên dữ liệu cũ, status failed; partial khi ghi được dữ
liệu nhưng seed polygon tỉnh không đọc được (province NULL toàn bộ).
Retry tôn trọng 429/Retry-After, 504 (Overpass bận) chờ lâu hơn,
không hammer.

HTTP: dùng lại client của culture_sync (trust_env=False + proxy/
SSL env tường minh — quirk no_proxy IPv6 của VM, xem TOOLS.md).
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import math
import time
from pathlib import Path

import httpx
from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .. import db
from ..core import config
from ..models import TransportPoint, TransportSyncRun
from ..utils.fold import norm
from . import culture_sync as _culture

logger = logging.getLogger("awing.transport_sync")

OVERPASS_ENDPOINT = "https://overpass-api.de/api/interpreter"
OSM_URL = "https://www.openstreetmap.org/{kind}/{osm_id}"
ATTRIBUTION = "© OpenStreetMap contributors"
LICENSE = "ODbL"

# Khóa chống 2 lần sync đồng thời (khác ACM 20261204, culture 20261209).
ADVISORY_LOCK_KEY = 20261212
# Khung tọa độ VN như culture_sync (ngoài khung = dữ liệu sai/loại).
LAT_MIN, LAT_MAX = 8.0, 24.0
LNG_MIN, LNG_MAX = 102.0, 110.0
_REQUEST_TIMEOUT = 240.0
_FETCH_RETRIES = 2
# Overpass bận trả 504: chờ nền dài hơn backoff thường.
_BUSY_WAIT_SECONDS = 30.0

# DATA duy nhất cho type -> priority (contract FE: sân bay lớn nhất
# -> bến xe/trạm nghỉ nhỏ nhất). Thêm/đổi loại hình sửa ở đây.
TRANSPORT_PRIORITY: dict[str, int] = {
    "airport": 5,
    "port": 4,
    "railway_station": 3,
    "metro_station": 2,
    "bus_rest": 1,
}
TRANSPORT_TYPES = tuple(TRANSPORT_PRIORITY)

# Bán kính dedupe (mét) theo loại: cùng type + cùng tên chuẩn hóa +
# trong bán kính này = cùng 1 địa điểm (node + polygon của nó).
_DEDUPE_RADIUS_M: dict[str, float] = {
    "airport": 2000.0,
    "port": 1000.0,
    "railway_station": 500.0,
    "metro_station": 500.0,
    "bus_rest": 300.0,
}

# Tag trạng thái chưa/không còn hoạt động (mọi loại).
_STATE_TAGS = (
    "construction",
    "proposed",
    "disused",
    "abandoned",
    "demolished",
    "razed",
    "closed",
)
# Nhãn generic cho bus_rest thiếu tên (không bịa tên riêng).
_GENERIC_BUS_REST_NAME = {
    "bus_station": "Bến xe",
    "rest_area": "Trạm dừng nghỉ",
    "services": "Trạm dừng nghỉ",
}

OVERPASS_QUERY = """[out:json][timeout:180];
area["ISO3166-1"="VN"][admin_level=2]->.vn;
(
  nwr["aeroway"="aerodrome"](area.vn);
  nwr["industrial"="port"](area.vn);
  nwr["landuse"="harbour"](area.vn);
  nwr["harbour"="yes"](area.vn);
  nwr["railway"="station"](area.vn);
  nwr["station"="subway"](area.vn);
  nwr["amenity"="bus_station"](area.vn);
  nwr["highway"="rest_area"](area.vn);
  nwr["highway"="services"](area.vn);
);
out center tags;"""

_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "scripts" / "data"
_PROVINCES_GEOJSON = _DATA_DIR / "vietnam-provinces.json"


# --- Map tỉnh: point-in-polygon trên seed GeoJSON -------------------------
# 1 polygon = (bbox, rings); rings[0] vòng ngoài, rings[1:] lỗ (holes).
# Tọa độ GeoJSON [lng, lat]. Bbox = (min_lng, min_lat, max_lng, max_lat).
_Polygon = tuple[tuple[float, float, float, float], list[list[tuple[float, float]]]]

_polygons_cache: list[tuple[str, list[_Polygon]]] | None = None


def _parse_geojson(data: dict) -> list[tuple[str, list[_Polygon]]]:
    """GeoJSON FeatureCollection -> [(province, [polygon...]), ...]."""
    out: list[tuple[str, list[_Polygon]]] = []
    for feature in data.get("features") or []:
        province = (feature.get("properties") or {}).get("province")
        geometry = feature.get("geometry") or {}
        if not province or not geometry:
            continue
        gtype = geometry.get("type")
        coords = geometry.get("coordinates") or []
        raw_polygons = [coords] if gtype == "Polygon" else coords
        if gtype not in ("Polygon", "MultiPolygon"):
            continue
        polygons: list[_Polygon] = []
        for raw in raw_polygons:
            rings: list[list[tuple[float, float]]] = []
            for ring in raw or []:
                pts = [(float(p[0]), float(p[1])) for p in ring if len(p) >= 2]
                if len(pts) >= 3:
                    rings.append(pts)
            if not rings:
                continue
            outer = rings[0]
            bbox = (
                min(p[0] for p in outer),
                min(p[1] for p in outer),
                max(p[0] for p in outer),
                max(p[1] for p in outer),
            )
            polygons.append((bbox, rings))
        if polygons:
            out.append((str(province), polygons))
    return out


def load_province_polygons(
    path: Path | None = None,
) -> list[tuple[str, list[_Polygon]]]:
    """Đọc seed ranh giới tỉnh (cache module; path tường minh cho test).

    Thiếu/hỏng file -> [] + log warning (sync vẫn chạy, province
    NULL toàn bộ, status partial) — như culture thiếu CSV admin.
    """
    global _polygons_cache
    if path is None and _polygons_cache is not None:
        return _polygons_cache
    target = path or _PROVINCES_GEOJSON
    try:
        polygons = _parse_geojson(json.loads(target.read_text(encoding="utf-8")))
    except Exception:
        logger.warning(
            "transport sync: không đọc được %s — province NULL toàn bộ",
            target,
            exc_info=True,
        )
        polygons = []
    if path is None:
        _polygons_cache = polygons
    return polygons


def _point_in_ring(lng: float, lat: float, ring: list[tuple[float, float]]) -> bool:
    """Ray casting: điểm trong vòng (kể cả biên xử lý theo thuật toán chuẩn)."""
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > lat) != (y2 > lat):
            x_cross = x1 + (lat - y1) * (x2 - x1) / (y2 - y1)
            if lng < x_cross:
                inside = not inside
    return inside


def province_for_point(
    lat: float,
    lng: float,
    polygons: list[tuple[str, list[_Polygon]]] | None = None,
) -> str | None:
    """Tên tỉnh app chứa điểm (None khi không khớp polygon nào)."""
    for province, polys in polygons if polygons is not None else load_province_polygons():
        for bbox, rings in polys:
            if not (bbox[0] <= lng <= bbox[2] and bbox[1] <= lat <= bbox[3]):
                continue
            if not _point_in_ring(lng, lat, rings[0]):
                continue
            if any(_point_in_ring(lng, lat, hole) for hole in rings[1:]):
                continue
            return province
    return None


# --- Phân loại + lọc element Overpass -------------------------------------


def classify(tags: dict) -> str | None:
    """Tags OSM -> transport type (đặc thù trước, 1 element 1 type)."""
    if tags.get("aeroway") == "aerodrome":
        return "airport"
    if tags.get("station") == "subway":
        return "metro_station"
    if tags.get("railway") == "station":
        return "railway_station"
    if (
        tags.get("industrial") == "port"
        or tags.get("landuse") == "harbour"
        or tags.get("harbour") == "yes"
    ):
        return "port"
    if tags.get("amenity") == "bus_station" or tags.get("highway") in (
        "rest_area",
        "services",
    ):
        return "bus_rest"
    return None


def _has_inactive_state(tags: dict) -> bool:
    """True khi element mang tag construction/proposed/disused/... đang bật."""
    for key in _STATE_TAGS:
        value = tags.get(key)
        if value is not None and str(value).strip().lower() not in ("", "no", "false"):
            return True
    return False


def _is_non_civil_airport(tags: dict) -> bool:
    """True khi tag OSM khẳng định sân bay không dân dụng (xem docstring)."""
    if "military" in tags:
        return True
    if tags.get("usage") == "military" or tags.get("operator:type") == "military":
        return True
    if tags.get("access") in ("private", "no", "military"):
        return True
    aerodrome_type = tags.get("aerodrome:type")
    if aerodrome_type:
        tokens = {
            t.strip().lower()
            for t in str(aerodrome_type).replace(";", "/").split("/")
            if t.strip()
        }
        # military/public (Cam Ranh) có dân dụng -> giữ; chỉ loại khi
        # mọi token đều là military/private.
        if tokens and tokens <= {"military", "private"}:
            return True
    return False


def _element_coord(element: dict) -> tuple[float, float] | None:
    """(lat, lng) của node hoặc center way/relation, trong khung VN."""
    center = element.get("center") or {}
    lat = element.get("lat", center.get("lat"))
    lng = element.get("lon", center.get("lon"))
    try:
        lat_f, lng_f = float(lat), float(lng)
    except (TypeError, ValueError):
        return None
    if lat_f == 0 and lng_f == 0:
        return None
    if not (LAT_MIN <= lat_f <= LAT_MAX and LNG_MIN <= lng_f <= LNG_MAX):
        return None
    return round(lat_f, 6), round(lng_f, 6)


def _haversine_m(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Khoảng cách mét giữa 2 điểm (dedupe)."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def parse_elements(
    elements: list[dict],
    retrieved_at: datetime.datetime,
    polygons: list[tuple[str, list[_Polygon]]],
    code_map: dict[str, str],
) -> tuple[list[dict], dict]:
    """Elements Overpass thô -> dòng transport_points (lọc + dedupe + map tỉnh).

    Trả (rows, stats): stats đếm fetched/kept/per_type và từng lý do
    loại (bad_coord/state/non_civil_airport/unnamed/unclassified),
    deduped, unnamed_kept, unmapped_province.
    """
    stats: dict = {
        "fetched": len(elements),
        "kept": 0,
        "per_type": {},
        "dropped_unclassified": 0,
        "dropped_bad_coord": 0,
        "dropped_state": 0,
        "dropped_non_civil_airport": 0,
        "dropped_unnamed": 0,
        "unnamed_kept": 0,
        "deduped": 0,
        "unmapped_province": 0,
    }
    candidates: list[dict] = []
    for element in elements:
        tags = element.get("tags") or {}
        kind = element.get("type")
        osm_id = element.get("id")
        transport_type = classify(tags)
        if transport_type is None or kind not in ("node", "way", "relation") or osm_id is None:
            stats["dropped_unclassified"] += 1
            continue
        coord = _element_coord(element)
        if coord is None:
            stats["dropped_bad_coord"] += 1
            continue
        if _has_inactive_state(tags):
            stats["dropped_state"] += 1
            continue
        if transport_type == "airport" and _is_non_civil_airport(tags):
            stats["dropped_non_civil_airport"] += 1
            continue
        name = (tags.get("name:vi") or tags.get("name") or "").strip()
        unnamed = not name
        if unnamed:
            if transport_type != "bus_rest":
                stats["dropped_unnamed"] += 1
                continue
            generic_key = (
                "bus_station"
                if tags.get("amenity") == "bus_station"
                else tags.get("highway")
            )
            name = _GENERIC_BUS_REST_NAME.get(generic_key, "Bến xe")
        lat, lng = coord
        candidates.append(
            {
                "source_id": f"osm:{kind}/{osm_id}",
                "type": transport_type,
                "name": name,
                "priority": TRANSPORT_PRIORITY[transport_type],
                "lat": lat,
                "lng": lng,
                "source_url": OSM_URL.format(kind=kind, osm_id=osm_id),
                "license": LICENSE,
                "attribution": ATTRIBUTION,
                "retrieved_at": retrieved_at,
                # Trường phụ cho dedupe, bỏ trước khi trả rows.
                "_unnamed": unnamed,
                "_n_tags": len(tags),
                "_kind_rank": 0 if kind == "node" else 1,
            }
        )

    # Dedupe theo (type, tên chuẩn hóa): giữ element tốt hơn trước
    # (có tên riêng > nhiều tag > way/relation), loại element còn lại
    # trong bán kính của element đã giữ.
    groups: dict[tuple[str, str], list[dict]] = {}
    for cand in candidates:
        groups.setdefault((cand["type"], norm(cand["name"])), []).append(cand)
    rows: list[dict] = []
    for (transport_type, _name_key), group in groups.items():
        group.sort(
            key=lambda c: (not c["_unnamed"], c["_n_tags"], c["_kind_rank"]),
            reverse=True,
        )
        kept_in_group: list[dict] = []
        radius = _DEDUPE_RADIUS_M[transport_type]
        for cand in group:
            duplicate = any(
                _haversine_m(cand["lat"], cand["lng"], k["lat"], k["lng"]) <= radius
                for k in kept_in_group
            )
            if duplicate:
                stats["deduped"] += 1
                continue
            kept_in_group.append(cand)
            rows.append(cand)

    for row in rows:
        province = province_for_point(row["lat"], row["lng"], polygons)
        row["province"] = province
        row["province_code"] = code_map.get(province) if province else None
        if province is None:
            stats["unmapped_province"] += 1
        if row.pop("_unnamed"):
            stats["unnamed_kept"] += 1
        row.pop("_n_tags")
        row.pop("_kind_rank")
        stats["per_type"][row["type"]] = stats["per_type"].get(row["type"], 0) + 1
    stats["kept"] = len(rows)
    rows.sort(key=lambda r: (-r["priority"], r["name"], r["source_id"]))
    return rows, stats


# --- Fetch Overpass --------------------------------------------------------


def _fetch_elements(client: httpx.Client) -> list[dict]:
    """1 query Overpass, trả elements thô (retry 2 lần, tôn trọng 429/504)."""
    last_exc: Exception | None = None
    for attempt in range(_FETCH_RETRIES + 1):
        try:
            resp = client.post(
                OVERPASS_ENDPOINT,
                data={"data": OVERPASS_QUERY},
                headers={
                    "User-Agent": "AWING-BE-transport-points/1.0",
                    "Accept": "application/json",
                },
                timeout=_REQUEST_TIMEOUT,
            )
            resp.raise_for_status()
            payload = resp.json()
            elements = payload.get("elements") if isinstance(payload, dict) else None
            if not isinstance(elements, list):
                raise RuntimeError(f"Overpass trả payload lạ: {str(payload)[:200]}")
            return elements
        except Exception as exc:  # noqa: BLE001 - retry rồi mới báo hỏng
            last_exc = exc
            logger.warning(
                "transport sync: Overpass fetch lần %d lỗi: %s", attempt + 1, exc
            )
            if attempt >= _FETCH_RETRIES:
                break
            wait = _culture._retry_after_seconds(exc)
            if wait is None:
                status = (
                    exc.response.status_code
                    if isinstance(exc, httpx.HTTPStatusError)
                    else None
                )
                # 504 = Overpass bận/quá tải: chờ nền dài, không hammer.
                wait = (
                    _BUSY_WAIT_SECONDS * (attempt + 1)
                    if status == 504
                    else 5 * (attempt + 1)
                )
            else:
                logger.info(
                    "transport sync: bị 429, chờ %.0fs theo Retry-After", wait
                )
            time.sleep(wait)
    raise RuntimeError(
        f"fetch Overpass hỏng sau {_FETCH_RETRIES + 1} lần: {last_exc}"
    )


# --- Sync 1 lần + worker (mirror culture_sync) -----------------------------


async def _upsert_and_prune(session: AsyncSession, rows: list[dict]) -> int:
    """Upsert toàn bộ + xóa stale trong 1 transaction (fetch OK mới gọi)."""
    stmt = pg_insert(TransportPoint).values(rows)
    update = {
        col.name: getattr(stmt.excluded, col.name)
        for col in TransportPoint.__table__.columns
        if col.name not in ("source_id", "type") and col.name != "synced_at"
    }
    update["synced_at"] = func.current_timestamp()
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["source_id", "type"], set_=update
        )
    )
    # Xóa stale theo cặp (source_id, type): element đổi type giữa 2
    # lần sync thì dòng type cũ cũng phải biến mất.
    await session.execute(
        delete(TransportPoint).where(
            tuple_(TransportPoint.source_id, TransportPoint.type).not_in(
                [(r["source_id"], r["type"]) for r in rows]
            )
        )
    )
    await session.commit()
    return len(rows)


async def run_sync_once() -> dict:
    """Chạy 1 lần đồng bộ Overpass -> transport_points.

    Trả ``{status, groups_fetched, rows_written, per_type,
    unmapped_province, error}`` — status ``ok`` / ``partial`` (ghi
    được nhưng seed polygon tỉnh hỏng, province NULL toàn bộ) /
    ``failed`` (fetch/parse/upsert hỏng hoặc 0 dòng sau lọc — dữ
    liệu cũ giữ nguyên) / ``skipped`` (lock đang giữ).
    groups_fetched = 1 khi query Overpass duy nhất fetch+parse OK.
    """
    lock_session = db.connect()
    session = db.connect()
    groups_fetched = 0
    rows_written = 0
    unmapped = 0
    per_type: dict[str, int] = {}
    detail: dict = {}
    status = "failed"
    error_text: str | None = None
    try:
        locked = (
            await lock_session.execute(
                select(func.pg_try_advisory_lock(ADVISORY_LOCK_KEY))
            )
        ).scalar()
        if not locked:
            logger.info("transport sync bỏ qua: 1 lần sync khác đang chạy (lock).")
            return {
                "status": "skipped",
                "groups_fetched": 0,
                "rows_written": 0,
                "per_type": {},
                "unmapped_province": 0,
                "error": "advisory lock đang giữ bởi lần sync khác",
            }

        polygons = load_province_polygons()
        # province_code resolve best-effort như culture (dùng lại
        # builder của culture_sync — 1 logic map tên tỉnh app -> mã ACM).
        code_map = await _culture._build_code_map(session)
        retrieved_at = datetime.datetime.now(datetime.UTC)
        try:
            with _culture._http_client() as client:
                elements = _fetch_elements(client)
            rows, stats = parse_elements(elements, retrieved_at, polygons, code_map)
            if not rows:
                raise RuntimeError(
                    "Overpass trả 0 dòng sau lọc — giữ dữ liệu cũ, không xóa stale"
                )
            groups_fetched = 1
            detail = stats
            per_type = stats["per_type"]
            unmapped = stats["unmapped_province"]
            rows_written = await _upsert_and_prune(session, rows)
            if not polygons:
                status = "partial"
                error_text = (
                    "seed ranh giới tỉnh không đọc được — province NULL toàn bộ"
                )
            else:
                status = "ok"
            logger.info(
                "transport sync: fetched=%s kept=%s per_type=%s deduped=%s "
                "unnamed_kept=%s dropped(state=%s non_civil=%s unnamed=%s "
                "bad_coord=%s) unmapped=%s",
                stats["fetched"], stats["kept"], per_type, stats["deduped"],
                stats["unnamed_kept"], stats["dropped_state"],
                stats["dropped_non_civil_airport"], stats["dropped_unnamed"],
                stats["dropped_bad_coord"], unmapped,
            )
        except Exception as exc:  # noqa: BLE001 - hỏng thì giữ dữ liệu cũ
            await session.rollback()
            status = "failed"
            error_text = str(exc)
            logger.warning("transport sync hỏng (giữ dữ liệu cũ): %s", exc)

        try:
            session.add(
                TransportSyncRun(
                    finished_at=datetime.datetime.now(datetime.UTC),
                    status=status,
                    groups_fetched=groups_fetched,
                    rows_written=rows_written,
                    unmapped_province=unmapped,
                    detail=json.dumps(detail, ensure_ascii=False) if detail else None,
                    error=error_text,
                )
            )
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception("transport sync: không ghi được dòng transport_sync_runs")
        logger.info(
            "transport sync xong: status=%s rows=%s unmapped=%s",
            status, rows_written, unmapped,
        )
        if rows_written > 0:
            await _culture._invalidate_data_cache()
        return {
            "status": status,
            "groups_fetched": groups_fetched,
            "rows_written": rows_written,
            "per_type": per_type,
            "unmapped_province": unmapped,
            "error": error_text,
        }
    finally:
        try:
            await lock_session.execute(
                select(func.pg_advisory_unlock(ADVISORY_LOCK_KEY))
            )
        except Exception:
            logger.debug("transport sync: nhả advisory lock lỗi", exc_info=True)
        try:
            await lock_session.rollback()
        except Exception:
            logger.debug("transport sync: rollback lock session lỗi", exc_info=True)
        for s in (lock_session, session):
            try:
                await s.close()
            except Exception:
                logger.debug("transport sync: đóng session lỗi", exc_info=True)


async def _last_ok_run_fresh(session: AsyncSession, interval_seconds: int) -> bool:
    """Lần chạy ``ok`` gần nhất còn trong 1 interval không (bỏ qua lần đầu)."""
    row = (
        await session.execute(
            select(TransportSyncRun.finished_at)
            .where(TransportSyncRun.status == "ok")
            .order_by(TransportSyncRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    finished = row if row.tzinfo is not None else row.replace(tzinfo=datetime.UTC)
    age = (datetime.datetime.now(datetime.UTC) - finished).total_seconds()
    return age < interval_seconds


class TransportSyncWorker:
    """Worker đồng bộ Transport Points (cùng mẫu CultureSyncWorker).

    run_sync_once dùng httpx sync + time.sleep nên 1 lần chạy chặn
    event loop vài chục giây — chấp nhận được vì 1 lần/tuần, BE 1
    replica (như culture).
    """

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
        """Chiếm cờ chạy (đồng bộ, không await giữa check/set nên không race)."""
        if self._busy:
            return False
        self._busy = True
        return True

    def _release(self) -> None:
        self._busy = False

    async def _do_run(self) -> dict:
        """Chạy 1 lần sync + cập nhật next_run_at (gọi khi đã chiếm cờ)."""
        result = await run_sync_once()
        self._next_run_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
            seconds=config.TRANSPORT_SYNC_INTERVAL_SECONDS
        )
        return result

    async def _run_guarded(self) -> dict | None:
        """Chạy 1 lần sync có cờ busy (None khi đang bận — bỏ qua kỳ này)."""
        if not self._acquire():
            logger.info("transport sync worker: đang chạy lần khác, bỏ qua kỳ này.")
            return None
        try:
            return await self._do_run()
        finally:
            self._release()

    async def _triggered_run(self) -> None:
        """Lần chạy do API trigger (nền): log kết quả, không raise ra ngoài."""
        try:
            result = await self._do_run()
            logger.info("transport sync worker: lần chạy trigger xong: %s", result)
        except Exception:
            logger.exception("transport sync worker: lần chạy trigger lỗi")
        finally:
            self._release()

    def run_now(self) -> bool:
        """Trigger chạy ngay (API admin): False khi đang chạy (API trả 409)."""
        if not self._acquire():
            return False
        asyncio.create_task(self._triggered_run())
        return True

    async def _skip_first_run_if_fresh(self) -> bool:
        """True khi lần chạy ok gần nhất còn trong 1 interval."""
        try:
            session = db.connect()
            try:
                return await _last_ok_run_fresh(
                    session, config.TRANSPORT_SYNC_INTERVAL_SECONDS
                )
            finally:
                await session.close()
        except Exception:
            logger.warning(
                "transport sync worker: không kiểm tra được lần chạy gần nhất "
                "— chạy như thường",
                exc_info=True,
            )
            return False

    async def _loop(self) -> None:
        await asyncio.sleep(config.TRANSPORT_SYNC_FIRST_RUN_DELAY_SECONDS)
        skip_first = False
        if self._running:
            skip_first = await self._skip_first_run_if_fresh()
        while self._running:
            if skip_first:
                skip_first = False
                self._next_run_at = datetime.datetime.now(
                    datetime.UTC
                ) + datetime.timedelta(seconds=config.TRANSPORT_SYNC_INTERVAL_SECONDS)
                logger.info(
                    "transport sync worker: lần ok gần nhất còn tươi, "
                    "bỏ qua lần chạy đầu."
                )
            else:
                try:
                    result = await self._run_guarded()
                    if result is not None:
                        logger.info("transport sync worker: kỳ sync xong: %s", result)
                except Exception:
                    logger.exception("transport sync worker: kỳ sync lỗi")
            await asyncio.sleep(config.TRANSPORT_SYNC_INTERVAL_SECONDS)

    def start(self) -> None:
        if self._task is not None:
            return
        if not config.TRANSPORT_SYNC_ENABLED:
            logger.info(
                "transport sync worker: TRANSPORT_SYNC_ENABLED=false — không "
                "chạy theo lịch (vẫn trigger được tay qua API admin)."
            )
            return
        self._running = True
        self._next_run_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
            seconds=config.TRANSPORT_SYNC_FIRST_RUN_DELAY_SECONDS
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


transport_sync_worker = TransportSyncWorker()
