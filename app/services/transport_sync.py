"""Đồng bộ Transport Points từ OpenStreetMap (ODbL) -> App DB.

Nguồn: Overpass API (không key, xem docs/transport-points-osm.md)
qua danh sách endpoint config.TRANSPORT_OVERPASS_ENDPOINTS — máy
chính overpass-api.de + mirror dự phòng kumi.systems/nchc.org.tw
(2026-12-14, sau 2 lần máy chính trả 502 cả 3 lần retry); cùng dữ
liệu OSM/ODbL ở mọi endpoint. /v1/transport-points chỉ đọc
bảng ``transport_points`` nên Overpass chết vẫn phục vụ dữ liệu đã
sync. Bảng riêng chỉ chứa dữ liệu OSM để phạm vi share-alike ODbL
(derivative database) gọn trong bảng này; attribution bắt buộc
"© OpenStreetMap contributors" ở mọi response.

5 query Overpass nhỏ/tuần, 1 query/loại (fair-use: sync tuần 5
query tổng vài trăm KB nằm sâu dưới giới hạn 10.000 query/ngày;
tách theo loại từ 2026-12-14 để 1 loại/máy hỏng không kéo cả lượt
sync — mirror mẫu per-group của culture_sync), ``out center tags``
lấy tâm cho way/relation, trong area ISO3166-1=VN:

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
lock riêng -> 5 query theo loại, mỗi query thử lần lượt các
endpoint (retry 2 lần/endpoint, backoff như cũ, 504 chờ nền dài;
429 thì KHÔNG chờ tại chỗ mà chuyển endpoint kế tiếp ngay +
cooldown endpoint đó tới hết Retry-After cho các loại sau trong
cùng lượt — Retry-After là giới hạn của từng instance, mirror là
máy khác; endpoint đã hỏng hết retry bị đánh dấu down, loại sau
thử endpoint còn khỏe trước, chỉ quay lại endpoint down khi mọi
endpoint khỏe đều hỏng) -> gộp element (railway/metro chồng nhau
dedupe theo kind/id) -> parse/lọc/dedupe/map tỉnh -> upsert + xóa
stale CHỈ cho loại fetch thành công và còn dòng sau lọc, trong 1
transaction -> ghi transport_sync_runs (detail kèm endpoint thành
công/lỗi của từng loại) -> nhả lock. Loại nào hỏng/0 element/0
dòng sau lọc thì giữ nguyên dữ liệu cũ của loại đó, các loại khác
vẫn ghi, status partial; hỏng cả 5 loại thì giữ nguyên toàn bộ,
status failed; partial cũng khi seed polygon tỉnh không đọc được
(province NULL toàn bộ).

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
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .. import db
from ..core import config
from ..models import TransportPoint, TransportSyncRun
from ..utils.fold import norm
from . import culture_sync as _culture

logger = logging.getLogger("awing.transport_sync")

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

# Selector Overpass theo loại (DATA): 5 query nhỏ thay 1 query gộp
# 9 selector cả nước (2026-12-14) — mỗi loại fetch/fallback/prune
# độc lập như nhóm culture. railway_station (railway=station) chứa
# cả ga metro, metro_station (station=subway) chồng lên nó: gộp
# element dedupe theo (kind, id) trước parse, classify() vẫn quyết
# type cuối; prune theo loại chỉ dựa trên query của chính loại đó.
_TRANSPORT_SELECTORS: dict[str, tuple[str, ...]] = {
    "airport": ('["aeroway"="aerodrome"]',),
    "port": (
        '["industrial"="port"]',
        '["landuse"="harbour"]',
        '["harbour"="yes"]',
    ),
    "railway_station": ('["railway"="station"]',),
    "metro_station": ('["station"="subway"]',),
    "bus_rest": (
        '["amenity"="bus_station"]',
        '["highway"="rest_area"]',
        '["highway"="services"]',
    ),
}


def _overpass_query(transport_type: str) -> str:
    """Query Overpass cho 1 loại trong area VN (timeout server 180s)."""
    selectors = "\n".join(
        f"  nwr{selector}(area.vn);"
        for selector in _TRANSPORT_SELECTORS[transport_type]
    )
    return (
        "[out:json][timeout:180];\n"
        'area["ISO3166-1"="VN"][admin_level=2]->.vn;\n'
        "(\n"
        f"{selectors}\n"
        ");\n"
        "out center tags;"
    )


TRANSPORT_QUERIES: dict[str, str] = {
    transport_type: _overpass_query(transport_type)
    for transport_type in TRANSPORT_PRIORITY
}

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


def _new_fetch_state() -> dict:
    """State endpoint dùng chung 1 lượt sync (cooldown 429 + down)."""
    return {"cooldown_until": {}, "down": set()}


def _fetch_type_elements(
    client: httpx.Client,
    transport_type: str,
    endpoints: tuple[str, ...] | list[str] | None = None,
    state: dict | None = None,
) -> tuple[list[dict], str]:
    """Fetch query của 1 loại, thử lần lượt endpoint, trả (elements, endpoint).

    Mỗi endpoint tối đa 1 + _FETCH_RETRIES lần thử với backoff cũ
    (5s/10s; 504 chờ nền 30s/60s). 429: không chờ tại chỗ — ghi
    cooldown tới hết Retry-After vào state dùng chung rồi chuyển
    endpoint kế tiếp ngay (giới hạn theo instance, mirror là máy
    khác; các loại sau trong cùng lượt cũng bỏ qua endpoint đang
    cooldown). Endpoint hỏng hết retry bị đánh dấu down trong state:
    loại sau thử endpoint còn khỏe trước, endpoint down chỉ được thử
    lại khi mọi endpoint khỏe đều hỏng. Mọi endpoint đều đang
    cooldown thì chờ tới cooldown sớm nhất hết hạn rồi thử lại 1
    lượt (tôn trọng Retry-After, không hammer). Hỏng toàn bộ ->
    RuntimeError liệt kê lỗi từng endpoint.
    """
    endpoint_list = list(endpoints or config.TRANSPORT_OVERPASS_ENDPOINTS)
    if state is None:
        state = _new_fetch_state()
    cooldown_until: dict[str, float] = state["cooldown_until"]
    down: set[str] = state["down"]
    query = TRANSPORT_QUERIES[transport_type]
    errors: list[str] = []
    waited_for_cooldown = False
    while True:
        now = time.monotonic()
        available = [
            endpoint
            for endpoint in endpoint_list
            if cooldown_until.get(endpoint, 0.0) <= now
        ]
        # Endpoint khỏe theo thứ tự config trước, endpoint down sau.
        ordered = [e for e in available if e not in down] + [
            e for e in available if e in down
        ]
        for endpoint in endpoint_list:
            remaining = cooldown_until.get(endpoint, 0.0) - now
            if remaining > 0:
                logger.info(
                    "transport sync: %s bỏ qua %s (cooldown 429 còn %.0fs)",
                    transport_type, endpoint, remaining,
                )
        for endpoint in ordered:
            last_exc: Exception | None = None
            for attempt in range(_FETCH_RETRIES + 1):
                try:
                    resp = client.post(
                        endpoint,
                        data={"data": query},
                        headers={
                            "User-Agent": "AWING-BE-transport-points/1.0",
                            "Accept": "application/json",
                        },
                        timeout=_REQUEST_TIMEOUT,
                    )
                    resp.raise_for_status()
                    payload = resp.json()
                    elements = (
                        payload.get("elements")
                        if isinstance(payload, dict)
                        else None
                    )
                    if not isinstance(elements, list):
                        raise RuntimeError(
                            f"Overpass trả payload lạ: {str(payload)[:200]}"
                        )
                    down.discard(endpoint)
                    logger.info(
                        "transport sync: %s fetch OK từ %s (%d element, lần thử %d)",
                        transport_type, endpoint, len(elements), attempt + 1,
                    )
                    return elements, endpoint
                except Exception as exc:  # noqa: BLE001 - retry/fallback rồi mới báo hỏng
                    last_exc = exc
                    logger.warning(
                        "transport sync: %s fetch %s lần %d lỗi: %s",
                        transport_type, endpoint, attempt + 1, exc,
                    )
                    wait_429 = _culture._retry_after_seconds(exc)
                    if wait_429 is not None:
                        cooldown_until[endpoint] = time.monotonic() + wait_429
                        logger.info(
                            "transport sync: %s bị 429 ở %s, cooldown %.0fs "
                            "theo Retry-After, chuyển endpoint kế tiếp ngay",
                            transport_type, endpoint, wait_429,
                        )
                        errors.append(f"{endpoint}: 429, cooldown {wait_429:.0f}s")
                        last_exc = None
                        break
                    if attempt >= _FETCH_RETRIES:
                        break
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
                    time.sleep(wait)
            if last_exc is not None:
                down.add(endpoint)
                errors.append(
                    f"{endpoint}: hỏng sau {_FETCH_RETRIES + 1} lần: {last_exc}"
                )
                logger.warning(
                    "transport sync: %s endpoint %s hỏng toàn bộ, "
                    "chuyển endpoint kế tiếp",
                    transport_type, endpoint,
                )
        # Không endpoint nào thành công ở lượt này. Nếu mọi endpoint
        # đều đang cooldown 429 và chưa chờ lần nào: chờ cooldown
        # sớm nhất hết hạn rồi thử lại đúng 1 lượt nữa.
        now = time.monotonic()
        future = [
            cooldown_until[endpoint]
            for endpoint in endpoint_list
            if cooldown_until.get(endpoint, 0.0) > now
        ]
        if (
            future
            and len(future) == len(endpoint_list)
            and not waited_for_cooldown
        ):
            wait = max(0.0, min(future) - now)
            logger.info(
                "transport sync: %s mọi endpoint đang cooldown 429, "
                "chờ %.0fs tới Retry-After sớm nhất",
                transport_type, wait,
            )
            time.sleep(wait)
            waited_for_cooldown = True
            continue
        raise RuntimeError(
            f"fetch Overpass {transport_type} hỏng ở mọi endpoint: "
            + "; ".join(errors)
        )


# --- Sync 1 lần + worker (mirror culture_sync) -----------------------------


async def _upsert_and_prune(
    session: AsyncSession, rows: list[dict], prune_types: list[str]
) -> int:
    """Upsert rows + xóa stale chỉ trong prune_types, 1 transaction.

    prune_types = loại fetch thành công và còn dòng sau lọc ở lượt
    này; loại hỏng/0 dòng không nằm trong danh sách nên dòng cũ của
    nó giữ nguyên. Element đổi type giữa 2 lần sync: dòng type cũ
    bị xóa khi type cũ thuộc prune_types (source_id không còn trong
    tập dòng của type đó).
    """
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
    for transport_type in prune_types:
        kept_ids = [r["source_id"] for r in rows if r["type"] == transport_type]
        if not kept_ids:
            continue
        await session.execute(
            delete(TransportPoint).where(
                TransportPoint.type == transport_type,
                TransportPoint.source_id.not_in(kept_ids),
            )
        )
    await session.commit()
    return len(rows)


async def run_sync_once() -> dict:
    """Chạy 1 lần đồng bộ Overpass -> transport_points (5 query theo loại).

    Trả ``{status, groups_fetched, rows_written, per_type,
    unmapped_province, failed_types, error}`` — status ``ok`` (cả 5
    loại xong) / ``partial`` (có loại hỏng hoặc seed polygon tỉnh
    hỏng, dòng cũ của loại hỏng giữ nguyên) / ``failed`` (không loại
    nào ghi được — dữ liệu cũ giữ nguyên toàn bộ) / ``skipped``
    (lock đang giữ). groups_fetched = số loại fetch thành công, còn
    dòng sau lọc và đã ghi (0–5).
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
    failed_types: list[str] = []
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
                "failed_types": [],
                "error": "advisory lock đang giữ bởi lần sync khác",
            }

        polygons = load_province_polygons()
        # province_code resolve best-effort như culture (dùng lại
        # builder của culture_sync — 1 logic map tên tỉnh app -> mã ACM).
        code_map = await _culture._build_code_map(session)
        retrieved_at = datetime.datetime.now(datetime.UTC)
        errors: list[str] = []
        fetch_detail: dict[str, dict] = {}
        elements_by_type: dict[str, list[dict]] = {}
        state = _new_fetch_state()
        for transport_type in TRANSPORT_TYPES:
            # Client MỚI cho mỗi loại như culture_sync (proxy giữ
            # keep-alive rồi chết lặng connection sau request đầu).
            try:
                with _culture._http_client() as client:
                    elements, endpoint = _fetch_type_elements(
                        client, transport_type, state=state
                    )
            except Exception as exc:  # noqa: BLE001 - hỏng 1 loại không dừng sync
                errors.append(f"{transport_type}: {exc}")
                fetch_detail[transport_type] = {"error": str(exc)}
                logger.warning(
                    "transport sync: %s fetch hỏng mọi endpoint: %s",
                    transport_type, exc,
                )
                continue
            if not elements:
                # 0 element cho 1 loại ở VN là dấu hiệu mirror trả
                # dữ liệu cụt/rỗng, không phải sự thật: giữ dữ liệu
                # cũ của loại này, không prune.
                message = (
                    "Overpass trả 0 element — giữ dữ liệu cũ của loại này"
                )
                errors.append(f"{transport_type}: {message}")
                fetch_detail[transport_type] = {
                    "endpoint": endpoint,
                    "elements": 0,
                    "error": message,
                }
                logger.warning(
                    "transport sync: %s %s (endpoint %s)",
                    transport_type, message, endpoint,
                )
                continue
            elements_by_type[transport_type] = elements
            fetch_detail[transport_type] = {
                "endpoint": endpoint,
                "elements": len(elements),
            }

        detail = {"fetch": fetch_detail}
        if elements_by_type:
            # Gộp element các loại, dedupe theo (kind, id): ga metro
            # xuất hiện ở cả query railway_station lẫn metro_station.
            merged: list[dict] = []
            seen: set[tuple] = set()
            for transport_type in TRANSPORT_TYPES:
                for element in elements_by_type.get(transport_type, []):
                    key = (element.get("type"), element.get("id"))
                    if key in seen:
                        continue
                    seen.add(key)
                    merged.append(element)
            try:
                rows, stats = parse_elements(
                    merged, retrieved_at, polygons, code_map
                )
                detail = {**stats, "fetch": fetch_detail}
                per_type = stats["per_type"]
                unmapped = stats["unmapped_province"]
                # Chỉ prune loại fetch OK và còn dòng sau lọc; loại
                # fetch OK nhưng 0 dòng sau lọc coi như hỏng (giữ cũ).
                prune_types = [
                    transport_type
                    for transport_type in elements_by_type
                    if per_type.get(transport_type, 0) > 0
                ]
                for transport_type in elements_by_type:
                    if transport_type not in prune_types:
                        message = (
                            "0 dòng sau lọc — giữ dữ liệu cũ của loại này"
                        )
                        errors.append(f"{transport_type}: {message}")
                        fetch_detail[transport_type]["error"] = message
                if not rows:
                    raise RuntimeError(
                        "Overpass trả 0 dòng sau lọc ở mọi loại — "
                        "giữ dữ liệu cũ, không xóa stale"
                    )
                rows_written = await _upsert_and_prune(
                    session, rows, prune_types
                )
                groups_fetched = len(prune_types)
                if not polygons:
                    errors.append(
                        "seed ranh giới tỉnh không đọc được — "
                        "province NULL toàn bộ"
                    )
                status = "partial" if errors else "ok"
                logger.info(
                    "transport sync: fetched=%s kept=%s per_type=%s deduped=%s "
                    "unnamed_kept=%s dropped(state=%s non_civil=%s unnamed=%s "
                    "bad_coord=%s) unmapped=%s fetch=%s",
                    stats["fetched"], stats["kept"], per_type, stats["deduped"],
                    stats["unnamed_kept"], stats["dropped_state"],
                    stats["dropped_non_civil_airport"], stats["dropped_unnamed"],
                    stats["dropped_bad_coord"], unmapped, fetch_detail,
                )
            except Exception as exc:  # noqa: BLE001 - hỏng thì giữ dữ liệu cũ
                await session.rollback()
                status = "failed"
                rows_written = 0
                groups_fetched = 0
                errors.append(str(exc))
                for transport_type in elements_by_type:
                    fetch_detail[transport_type].setdefault(
                        "error", f"ghi DB hỏng: {exc}"
                    )
                logger.warning("transport sync hỏng (giữ dữ liệu cũ): %s", exc)
        else:
            status = "failed"
            logger.warning(
                "transport sync hỏng cả 5 loại (giữ dữ liệu cũ): %s", errors
            )

        failed_types = [
            transport_type
            for transport_type in TRANSPORT_TYPES
            if "error" in fetch_detail.get(transport_type, {})
        ]
        error_text = "; ".join(errors) if errors else None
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
            "transport sync xong: status=%s groups=%s rows=%s unmapped=%s "
            "failed_types=%s",
            status, groups_fetched, rows_written, unmapped, failed_types,
        )
        if rows_written > 0:
            await _culture._invalidate_data_cache()
        return {
            "status": status,
            "groups_fetched": groups_fetched,
            "rows_written": rows_written,
            "per_type": per_type,
            "unmapped_province": unmapped,
            "failed_types": failed_types,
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
