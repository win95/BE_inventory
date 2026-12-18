"""Đồng bộ Culture Points từ Wikidata (CC0, không key) -> App DB.

Nguồn: SPARQL endpoint https://query.wikidata.org/sparql (xem
docs/culture-points-wikidata.md — câu query đầy đủ + số lượng live
2026-12-09 trong docstring từng nhóm dưới đây). /v1/culture-points
chỉ đọc bảng ``culture_points`` nên Wikidata chết API vẫn phục vụ
dữ liệu đã sync.

5 nhóm (slug chung BE+FE), mỗi nhóm 1 câu SPARQL lấy QID, tên (vi ưu
tiên, fallback en qua label service), mô tả, P625 (tọa độ), P131
(đơn vị hành chính), wikibase:sitelinks + P757 optional (ưu tiên
hiển thị priority_tier large/medium/small — ngưỡng config
CULTURE_PRIORITY_SITELINKS_*, chốt theo phân bố thật 2026-12-12,
xem docs/culture-points-wikidata.md; thêm trường, không thêm
request) — chỉ bản ghi CÓ tọa độ hợp lệ (trong khung VN
lat 8–24, lng 102–110, không 0,0); dedupe theo QID, lấy dòng đầu
(ORDER BY ... ?coord nên "đầu" là ổn định giữa các lần chạy):

- heritage (Di tích/Di sản): P757 (mã UNESCO) HOẶC P31/P279* thuộc
  {Q9259 World Heritage Site, Q839954 archaeological site,
  Q1081138 historic site, Q4989906 monument}, P17=Q881. Live
  2026-12-09: 82 QID có tọa độ, trừ 1 tọa độ ngoài VN (Q96413999
  Vietnam Veterans Memorial, Point(-122.9 47.03) — P17=Q881 nhưng
  tọa độ ở bang Washington, Mỹ) -> 81 dòng. Riêng P31=Q9259 trực
  tiếp chỉ có 1 (Quần thể Di tích Cố đô Huế) nên KHÔNG đủ: 20/22
  bản ghi P757 có tọa độ mới là di sản UNESCO thật của VN.
- museum (Bảo tàng/Không gian nghệ thuật): P31/P279* Q33506 museum,
  P17=Q881. Live: 53 QID.
- craft_village (Làng nghề): nhãn vi chứa "làng nghề" (không có
  class P31 nào cho làng nghề — 4 item biết tới đều không có P31),
  P17=Q881, CÓ P625. Live: 0 — 4 item đều không có tọa độ nên nhóm
  này rỗng theo đúng luật "chỉ lấy bản ghi có tọa độ", không bịa thêm.
- festival (Lễ hội): P31/P279* Q132241 festival, P17=Q881, CÓ P625.
  Live: 1 (25 lễ hội không tọa độ bị loại theo đúng luật).
- community (Địa điểm văn hóa cộng đồng): P31/P279* thuộc
  {Q4161959 Vietnamese communal house (đình làng), Q5061188 house
  of culture (nhà văn hóa), Q1329623 cultural center}, P17=Q881.
  Live: 19 QID.

Map tỉnh: P131 (QID) -> tên tỉnh app qua DATA
scripts/data/wikidata_admin_units.csv (74 QID, resolve bằng cách đi
ngược chuỗi P131 tới khi gặp tên tỉnh trong provinces.csv /
province_aliases.csv — xem /tmp/wd_explore/resolve_admins2.py lúc
build; sync chỉ tra cứu, không hardcode tên tỉnh). Không map được
(thiếu P131 hoặc QID chưa có trong CSV) -> province NULL, vẫn hiển
thị toàn quốc, KHÔNG gán nhầm tỉnh khác; số lượng báo trong summary
``unmapped_province``. province_code (mã ACM) resolve thêm lúc sync
từ acm_province_daily (best-effort: NULL khi ACM chưa sync —
endpoint lọc fallback theo tên tỉnh).

Chu kỳ: Wikidata đổi chậm — CultureSyncWorker chạy 1 lần/tuần
(CULTURE_SYNC_INTERVAL_SECONDS, mặc định 604800s); lần đầu trễ 600s
sau boot và bỏ qua nếu lần chạy ``ok`` gần nhất còn tươi. Trigger tay
qua API admin POST /v1/admin/sync/culture/run (trả 202, chạy nền);
không còn CLI (đã xóa app/sync_culture.py, thiết kế lại không script
2026-12-10). Mỗi lần chạy: lock advisory -> fetch từng nhóm -> upsert từng nhóm
trong 1 transaction riêng -> xóa dòng cũ của nhóm đã fetch OK mà lần
này không còn (nhóm fetch hỏng thì GIỮ nguyên dòng cũ, status
``partial``) -> ghi 1 dòng ``culture_sync_runs`` -> nhả lock. Giữa 2
query WDQS cách nhau tối thiểu 60s (limit 1 req/phút khi WDQS outage);
gặp 429 thì chờ theo Retry-After (mặc định 60s) rồi retry.

HTTP: httpx (dep runtime). VM có no_proxy chứa IPv6 bracket làm
httpx lỗi InvalidURL khi đọc env (xem TOOLS.md) nên client dùng
``trust_env=False`` + truyền proxy tường minh từ HTTPS_PROXY, verify
theo SSL_CERT_FILE (egress MITM) khi có — trên máy tran (không có
proxy env) thì đi trực tiếp, verify mặc định.
"""

from __future__ import annotations

import asyncio
import csv
import datetime
import json
import logging
import os
import re
import ssl
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from .. import db
from ..core import config
from ..data_api.vn_tz import VN_TZ
from ..models import CulturePoint, CultureSyncRun
from ..repositories import acm_read_repo
from ..utils.fold import norm

logger = logging.getLogger("awing.culture_sync")

SPARQL_ENDPOINT = "https://query.wikidata.org/sparql"
WIKIDATA_URL = "https://www.wikidata.org/wiki/{qid}"
ATTRIBUTION = "Wikidata, CC0"
LICENSE = "CC0"

# Khóa chống 2 lần sync đồng thời (khác key ACM_SYNC 20261204).
ADVISORY_LOCK_KEY = 20261209
# Khung tọa độ VN (lat 8–24, lng 102–110) — ngoài khung = dữ liệu sai
# (vd Q96413999 P17=Q881 nhưng tọa độ ở Mỹ), loại bỏ, không bịa lại.
LAT_MIN, LAT_MAX = 8.0, 24.0
LNG_MIN, LNG_MAX = 102.0, 110.0
_REQUEST_TIMEOUT = 180.0
_FETCH_RETRIES = 2
# WDQS giới hạn 1 req/phút (429 "Aggressively rate-limiting to 1 req /
# min" khi outage 2026-12-10): giãn cách tối thiểu giữa 2 query.
_WDQS_MIN_GAP_SECONDS = 60.0
# Chờ mặc định khi 429 không kèm Retry-After.
_RATE_LIMIT_WAIT_DEFAULT = 60.0
# Monotonic lúc bắt đầu request WDQS gần nhất (giãn cách giữa các nhóm).
_LAST_WDQS_REQUEST_AT: float | None = None

CULTURE_TYPES = ("heritage", "museum", "craft_village", "festival", "community")

# --- Câu SPARQL theo nhóm (số lượng live 2026-12-09 trong docstring) ---
_QUERIES: dict[str, str] = {
    "heritage": """
SELECT ?item ?itemLabel ?itemDescription ?coord ?admin ?adminLabel ?sitelinks ?unescoId WHERE {
  { ?item wdt:P757 ?id ; wdt:P17 wd:Q881 ; wdt:P625 ?coord . }
  UNION
  { ?item wdt:P31/wdt:P279* ?cls ; wdt:P17 wd:Q881 ; wdt:P625 ?coord .
    VALUES ?cls { wd:Q9259 wd:Q839954 wd:Q1081138 wd:Q4989906 } }
  OPTIONAL { ?item wdt:P131 ?admin }
  OPTIONAL { ?item wdt:P757 ?unescoId }
  ?item wikibase:sitelinks ?sitelinks .
  SERVICE wikibase:label { bd:serviceParam wikibase:language "vi,en". }
} ORDER BY ?item ?coord ?admin""",
    "museum": """
SELECT ?item ?itemLabel ?itemDescription ?coord ?admin ?adminLabel ?sitelinks ?unescoId WHERE {
  ?item wdt:P31/wdt:P279* wd:Q33506 ; wdt:P17 wd:Q881 ; wdt:P625 ?coord .
  OPTIONAL { ?item wdt:P131 ?admin }
  OPTIONAL { ?item wdt:P757 ?unescoId }
  ?item wikibase:sitelinks ?sitelinks .
  SERVICE wikibase:label { bd:serviceParam wikibase:language "vi,en". }
} ORDER BY ?item ?coord ?admin""",
    "craft_village": """
SELECT ?item ?itemLabel ?itemDescription ?coord ?admin ?adminLabel ?sitelinks ?unescoId WHERE {
  ?item rdfs:label ?l ; wdt:P17 wd:Q881 ; wdt:P625 ?coord .
  FILTER(LANG(?l) = "vi" && CONTAINS(LCASE(?l), "làng nghề"))
  OPTIONAL { ?item wdt:P131 ?admin }
  OPTIONAL { ?item wdt:P757 ?unescoId }
  ?item wikibase:sitelinks ?sitelinks .
  SERVICE wikibase:label { bd:serviceParam wikibase:language "vi,en". }
} ORDER BY ?item ?coord ?admin""",
    "festival": """
SELECT ?item ?itemLabel ?itemDescription ?coord ?admin ?adminLabel ?sitelinks ?unescoId WHERE {
  ?item wdt:P31/wdt:P279* wd:Q132241 ; wdt:P17 wd:Q881 ; wdt:P625 ?coord .
  OPTIONAL { ?item wdt:P131 ?admin }
  OPTIONAL { ?item wdt:P757 ?unescoId }
  ?item wikibase:sitelinks ?sitelinks .
  SERVICE wikibase:label { bd:serviceParam wikibase:language "vi,en". }
} ORDER BY ?item ?coord ?admin""",
    "community": """
SELECT ?item ?itemLabel ?itemDescription ?coord ?admin ?adminLabel ?sitelinks ?unescoId WHERE {
  ?item wdt:P31/wdt:P279* ?cls ; wdt:P17 wd:Q881 ; wdt:P625 ?coord .
  VALUES ?cls { wd:Q4161959 wd:Q5061188 wd:Q1329623 }
  OPTIONAL { ?item wdt:P131 ?admin }
  OPTIONAL { ?item wdt:P757 ?unescoId }
  ?item wikibase:sitelinks ?sitelinks .
  SERVICE wikibase:label { bd:serviceParam wikibase:language "vi,en". }
} ORDER BY ?item ?coord ?admin""",
}

_DATA_DIR = Path(__file__).resolve().parent.parent.parent / "scripts" / "data"
_ADMIN_CSV = _DATA_DIR / "wikidata_admin_units.csv"

_COORD_RE = re.compile(r"Point\(\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s*\)")


def _http_client() -> httpx.Client:
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    # httpx 0.29 deprecates verify=<str>: dùng SSLContext với cafile.
    cafile = os.environ.get("SSL_CERT_FILE")
    verify = ssl.create_default_context(cafile=cafile) if cafile else True
    return httpx.Client(
        proxy=proxy, trust_env=False, verify=verify, timeout=_REQUEST_TIMEOUT
    )


def _retry_after_seconds(exc: Exception) -> float | None:
    """Số giây nên chờ nếu lỗi là 429 (đọc Retry-After), else None."""
    resp = exc.response if isinstance(exc, httpx.HTTPStatusError) else None
    if resp is None or resp.status_code != 429:
        return None
    raw = resp.headers.get("Retry-After")
    if raw is None:
        return _RATE_LIMIT_WAIT_DEFAULT
    try:
        return max(float(raw), _RATE_LIMIT_WAIT_DEFAULT)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        when = None
    if when is not None:
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.UTC)
        delta = (when - datetime.datetime.now(datetime.UTC)).total_seconds()
        return max(delta, _RATE_LIMIT_WAIT_DEFAULT)
    return _RATE_LIMIT_WAIT_DEFAULT


def _pace_wdqs_request() -> None:
    """Chờ đủ 60s kể từ request WDQS trước (limit 1 req/phút)."""
    global _LAST_WDQS_REQUEST_AT
    now = time.monotonic()
    if _LAST_WDQS_REQUEST_AT is not None:
        wait = _WDQS_MIN_GAP_SECONDS - (now - _LAST_WDQS_REQUEST_AT)
        if wait > 0:
            logger.info("culture sync: chờ %.0fs trước query WDQS (limit 1 req/phút)", wait)
            time.sleep(wait)
            now = time.monotonic()
    _LAST_WDQS_REQUEST_AT = now


def _fetch_group(client: httpx.Client, culture_type: str) -> list[dict]:
    """Gọi SPARQL cho 1 nhóm, trả bindings thô (retry 2 lần, tôn trọng 429)."""
    last_exc: Exception | None = None
    for attempt in range(_FETCH_RETRIES + 1):
        try:
            _pace_wdqs_request()
            resp = client.get(
                SPARQL_ENDPOINT,
                params={"query": _QUERIES[culture_type], "format": "json"},
                headers={
                    "User-Agent": "AWING-BE-culture-points/1.0",
                    "Accept": "application/sparql-results+json",
                },
            )
            resp.raise_for_status()
            return resp.json()["results"]["bindings"]
        except Exception as exc:  # noqa: BLE001 - retry rồi mới báo hỏng nhóm
            last_exc = exc
            logger.warning(
                "culture sync: %s fetch lần %d lỗi: %s",
                culture_type, attempt + 1, exc,
            )
            if attempt >= _FETCH_RETRIES:
                break
            wait = _retry_after_seconds(exc)
            if wait is None:
                wait = 5 * (attempt + 1)
            else:
                logger.info(
                    "culture sync: %s bị 429, chờ %.0fs theo Retry-After",
                    culture_type, wait,
                )
            time.sleep(wait)
    raise RuntimeError(f"fetch {culture_type} hỏng sau {_FETCH_RETRIES + 1} lần: {last_exc}")


def _parse_coord(raw: str) -> tuple[float, float] | None:
    """'Point(lng lat)' -> (lat, lng) nếu trong khung VN, else None."""
    m = _COORD_RE.match(raw or "")
    if not m:
        return None
    lng, lat = float(m.group(1)), float(m.group(2))
    if lat == 0 and lng == 0:
        return None
    if not (LAT_MIN <= lat <= LAT_MAX and LNG_MIN <= lng <= LNG_MAX):
        return None
    # Làm tròn 6 chữ số thập phân (~11 cm) cho ổn định: Wikidata trả
    # cùng 1 điểm với nhiều độ chính xác khác nhau (vd 21.040555555 vs
    # 21.0406); endpoint + test đều dùng dạng 6 số.
    return round(lat, 6), round(lng, 6)


def _load_admin_map() -> dict[str, str | None]:
    """P131 QID -> tên tỉnh app (DATA csv; province rỗng = chưa map)."""
    mapping: dict[str, str | None] = {}
    if not _ADMIN_CSV.exists():
        logger.warning("culture sync: thiếu %s — mọi dòng province NULL", _ADMIN_CSV)
        return mapping
    with open(_ADMIN_CSV, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            mapping[row["admin_qid"]] = row.get("province") or None
    return mapping


_ACM_NAME_PREFIXES = ("thanhpho", "tinh")


def _strip_acm_prefix(name: str) -> str:
    """Bỏ tiền tố hành chính khỏi tên tỉnh ACM (bản sao của
    data_api/params._strip_acm_prefix — sync không import params)."""
    folded = norm(name)
    for prefix in _ACM_NAME_PREFIXES:
        if folded.startswith(prefix):
            return folded[len(prefix):]
    return folded


async def _build_code_map(session: AsyncSession) -> dict[str, str]:
    try:
        rows = await acm_read_repo.list_province_code_names(session)
    except Exception:
        logger.warning(
            "culture sync: không đọc được acm_province_daily — province_code NULL",
            exc_info=True,
        )
        return {}
    mapping: dict[str, str] = {}
    try:
        from ..repositories import provinces as provinces_repo

        app_names = await provinces_repo.list_province_names(session)
    except Exception:
        logger.warning(
            "culture sync: không đọc được bảng provinces — province_code NULL",
            exc_info=True,
        )
        return {}
    by_norm = {norm(name): name for name in app_names}
    for row in rows:
        want = _strip_acm_prefix(row["province_name"])
        app_name = by_norm.get(want) or by_norm.get(norm(row["province_name"]))
        if app_name:
            mapping.setdefault(app_name, row["province_code"])
    return mapping


def parse_bindings(
    bindings: list[dict],
    culture_type: str,
    retrieved_at: datetime.datetime,
    admin_map: dict[str, str | None],
    code_map: dict[str, str],
) -> tuple[list[dict], dict]:
    """Bindings SPARQL thô -> dòng culture_points (dedupe theo QID).

    Trả (rows, stats): stats đếm fetched/kept/dropped_no_label/
    dropped_bad_coord/no_admin/admin_unmapped.
    """
    rows: list[dict] = []
    seen: set[str] = set()
    stats = {
        "fetched": len(bindings),
        "kept": 0,
        "dropped_no_label": 0,
        "dropped_bad_coord": 0,
        "no_admin": 0,
        "admin_unmapped": 0,
    }
    for b in bindings:
        qid = (b.get("item") or {}).get("value", "").rsplit("/", 1)[-1]
        if not qid or qid in seen:
            continue
        name = (b.get("itemLabel") or {}).get("value")
        if not name:
            stats["dropped_no_label"] += 1
            continue
        coord = _parse_coord((b.get("coord") or {}).get("value", ""))
        if coord is None:
            stats["dropped_bad_coord"] += 1
            continue
        seen.add(qid)
        lat, lng = coord
        # Ưu tiên hiển thị (2026-12-12): sitelinks = wikibase:sitelinks
        # (mọi item đều có, kể cả 0), unesco = có P757. Parse phòng thủ:
        # thiếu/hỏng -> 0/False, không loại dòng vì 2 trường phụ này.
        try:
            sitelinks = max(int((b.get("sitelinks") or {}).get("value")), 0)
        except (TypeError, ValueError):
            sitelinks = 0
        unesco = bool((b.get("unescoId") or {}).get("value"))
        admin_qid = (b.get("admin") or {}).get("value", "").rsplit("/", 1)[-1] or None
        province: str | None = None
        if not admin_qid:
            stats["no_admin"] += 1
        else:
            province = admin_map.get(admin_qid)
            if province is None:
                stats["admin_unmapped"] += 1
        rows.append(
            {
                "qid": qid,
                "type": culture_type,
                "name": name,
                "province": province,
                "province_code": code_map.get(province) if province else None,
                "lat": lat,
                "lng": lng,
                "admin_unit": (b.get("adminLabel") or {}).get("value"),
                "description": (b.get("itemDescription") or {}).get("value"),
                "source_url": WIKIDATA_URL.format(qid=qid),
                "license": LICENSE,
                "attribution": ATTRIBUTION,
                "sitelinks": sitelinks,
                "unesco": unesco,
                "retrieved_at": retrieved_at,
            }
        )
        stats["kept"] += 1
    return rows, stats


async def _upsert(session: AsyncSession, rows: list[dict]) -> int:
    """Upsert 1 nhóm vào culture_points (theo mẫu acm_sync._upsert)."""
    if not rows:
        return 0
    stmt = pg_insert(CulturePoint).values(rows)
    update = {
        col.name: getattr(stmt.excluded, col.name)
        for col in CulturePoint.__table__.columns
        if col.name not in ("qid", "type") and col.name != "synced_at"
    }
    update["synced_at"] = func.current_timestamp()
    await session.execute(
        stmt.on_conflict_do_update(index_elements=["qid", "type"], set_=update)
    )
    await session.commit()
    return len(rows)


async def _invalidate_data_cache() -> None:
    """Xoá cache /v1 sau khi sync đã ghi dòng (như acm_sync)."""
    try:
        from ..data_api import cache

        n = await cache.clear()
        logger.info("culture sync: đã xoá cache /v1 (%d mục)", n)
    except Exception:
        logger.warning(
            "culture sync: xoá cache /v1 lỗi (dữ liệu sẽ tươi lại khi hết TTL)",
            exc_info=True,
        )


async def run_sync_once() -> dict:
    """Chạy 1 lần đồng bộ Wikidata -> culture_points.

    Trả ``{status, groups_fetched, rows_written, per_type,
    unmapped_province, error}`` — status ``ok`` / ``partial`` (có nhóm
    hỏng, dòng cũ của nhóm đó giữ nguyên) / ``failed`` (không nhóm nào
    xong) / ``skipped`` (lock đang giữ bởi lần sync khác).
    """
    lock_session = db.connect()
    session = db.connect()
    groups_fetched = 0
    rows_written = 0
    unmapped = 0
    per_type: dict[str, int] = {}
    errors: list[str] = []
    try:
        locked = (
            await lock_session.execute(
                select(func.pg_try_advisory_lock(ADVISORY_LOCK_KEY))
            )
        ).scalar()
        if not locked:
            logger.info("culture sync bỏ qua: 1 lần sync khác đang chạy (lock).")
            return {
                "status": "skipped",
                "groups_fetched": 0,
                "rows_written": 0,
                "per_type": {},
                "unmapped_province": 0,
                "error": "advisory lock đang giữ bởi lần sync khác",
            }

        admin_map = _load_admin_map()
        code_map = await _build_code_map(session)
        retrieved_at = datetime.datetime.now(datetime.UTC)

        for culture_type in CULTURE_TYPES:
            # Client MỚI cho mỗi nhóm (không tái dùng 1 client cho cả 5
            # nhóm): egress proxy của VM giữ keep-alive rồi "chết lặng"
            # connection sau request đầu — request thứ 2 tái dùng
            # connection cũ thì treo tới read timeout. Bằng chứng live:
            # heritage luôn xong, museum treo 3 lần × 180s trong 2 lần
            # sync (2026-12-09), trong khi gọi lẻ bằng connection mới
            # thì museum về 200 trong 3.4s.
            with _http_client() as client:
                try:
                    bindings = _fetch_group(client, culture_type)
                except Exception as exc:  # noqa: BLE001 - hỏng 1 nhóm không dừng sync
                    errors.append(f"{culture_type}: {exc}")
                    logger.warning("culture sync: %s fetch hỏng: %s", culture_type, exc)
                    continue
                rows, stats = parse_bindings(
                    bindings, culture_type, retrieved_at, admin_map, code_map
                )
                try:
                    n = await _upsert(session, rows)
                    # Xóa dòng cũ của nhóm này mà lần fetch này không còn.
                    await session.execute(
                        delete(CulturePoint).where(
                            CulturePoint.type == culture_type,
                            CulturePoint.qid.not_in([r["qid"] for r in rows]),
                        )
                    )
                    await session.commit()
                except Exception as exc:  # noqa: BLE001 - hỏng 1 nhóm không dừng sync
                    await session.rollback()
                    errors.append(f"{culture_type} (upsert): {exc}")
                    logger.warning("culture sync: %s upsert hỏng: %s", culture_type, exc)
                    continue
                groups_fetched += 1
                rows_written += n
                per_type[culture_type] = n
                unmapped += stats["no_admin"] + stats["admin_unmapped"]
                logger.info(
                    "culture sync: %s fetched=%s kept=%s no_label=%s bad_coord=%s "
                    "no_admin=%s admin_unmapped=%s",
                    culture_type, stats["fetched"], stats["kept"],
                    stats["dropped_no_label"], stats["dropped_bad_coord"],
                    stats["no_admin"], stats["admin_unmapped"],
                )

        if errors and groups_fetched == 0:
            status = "failed"
        elif errors:
            status = "partial"
        else:
            status = "ok"
        error_text = "; ".join(errors) if errors else None
        try:
            session.add(
                CultureSyncRun(
                    finished_at=datetime.datetime.now(datetime.UTC),
                    status=status,
                    groups_fetched=groups_fetched,
                    rows_written=rows_written,
                    unmapped_province=unmapped,
                    detail=json.dumps(per_type, ensure_ascii=False),
                    error=error_text,
                )
            )
            await session.commit()
        except Exception:
            await session.rollback()
            logger.exception("culture sync: không ghi được dòng culture_sync_runs")
        logger.info(
            "culture sync xong: status=%s groups=%s rows=%s unmapped=%s",
            status, groups_fetched, rows_written, unmapped,
        )
        if rows_written > 0:
            await _invalidate_data_cache()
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
            logger.debug("culture sync: nhả advisory lock lỗi", exc_info=True)
        try:
            await lock_session.rollback()
        except Exception:
            logger.debug("culture sync: rollback lock session lỗi", exc_info=True)
        for s in (lock_session, session):
            try:
                await s.close()
            except Exception:
                logger.debug("culture sync: đóng session lỗi", exc_info=True)


async def _last_ok_run_fresh(session: AsyncSession, interval_seconds: int) -> bool:
    """Lần chạy ``ok`` gần nhất còn trong 1 interval không (để bỏ qua lần chạy đầu sau restart)."""
    row = (
        await session.execute(
            select(CultureSyncRun.finished_at)
            .where(CultureSyncRun.status == "ok")
            .order_by(CultureSyncRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if row is None:
        return False
    finished = row if row.tzinfo is not None else row.replace(tzinfo=datetime.UTC)
    age = (datetime.datetime.now(datetime.UTC) - finished).total_seconds()
    return age < interval_seconds


class CultureSyncWorker:
    """Worker đồng bộ Culture Points (cùng mẫu AcmSyncWorker).

    Lưu ý: run_sync_once dùng httpx sync + time.sleep nên 1 lần chạy
    (5–10 phút) chặn event loop — chấp nhận được vì chỉ 1 lần/tuần và
    BE 1 replica; không chạy to_thread (engine asyncpg gắn với loop
    chính). Muốn không chặn thì tách worker ra service riêng (đã ghi
    trong comment k8s/deployment.yaml).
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
        """Chiếm cờ chạy (đồng bộ, không await giữa check/set nên không race trên 1 loop)."""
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
            seconds=config.CULTURE_SYNC_INTERVAL_SECONDS
        )
        return result

    async def _run_guarded(self) -> dict | None:
        """Chạy 1 lần sync có cờ busy (trả None khi đang bận — bỏ qua kỳ này)."""
        if not self._acquire():
            logger.info("culture sync worker: đang chạy 1 lần sync khác, bỏ qua kỳ này.")
            return None
        try:
            return await self._do_run()
        finally:
            self._release()

    async def _triggered_run(self) -> None:
        """Lần chạy do API trigger (nền): log kết quả, không raise ra ngoài."""
        try:
            result = await self._do_run()
            logger.info("culture sync worker: lần chạy trigger xong: %s", result)
        except Exception:
            logger.exception("culture sync worker: lần chạy trigger lỗi")
        finally:
            self._release()

    def run_now(self) -> bool:
        """Trigger chạy ngay (API admin): False khi worker đang chạy (API trả 409)."""
        if not self._acquire():
            return False
        asyncio.create_task(self._triggered_run())
        return True

    async def _skip_first_run_if_fresh(self) -> bool:
        """True khi lần chạy ok gần nhất còn trong 1 interval (bỏ qua lần chạy đầu)."""
        try:
            session = db.connect()
            try:
                return await _last_ok_run_fresh(
                    session, config.CULTURE_SYNC_INTERVAL_SECONDS
                )
            finally:
                await session.close()
        except Exception:
            logger.warning(
                "culture sync worker: không kiểm tra được lần chạy gần nhất — chạy như thường",
                exc_info=True,
            )
            return False

    async def _loop(self) -> None:
        await asyncio.sleep(config.CULTURE_SYNC_FIRST_RUN_DELAY_SECONDS)
        skip_first = False
        if self._running:
            skip_first = await self._skip_first_run_if_fresh()
        while self._running:
            if skip_first:
                skip_first = False
                self._next_run_at = datetime.datetime.now(
                    datetime.UTC
                ) + datetime.timedelta(seconds=config.CULTURE_SYNC_INTERVAL_SECONDS)
                logger.info(
                    "culture sync worker: lần ok gần nhất còn tươi, bỏ qua lần chạy đầu."
                )
            else:
                try:
                    result = await self._run_guarded()
                    if result is not None:
                        logger.info("culture sync worker: kỳ sync xong: %s", result)
                except Exception:
                    logger.exception("culture sync worker: kỳ sync lỗi")
            await asyncio.sleep(config.CULTURE_SYNC_INTERVAL_SECONDS)

    def start(self) -> None:
        if self._task is not None:
            return
        if not config.CULTURE_SYNC_ENABLED:
            logger.info(
                "culture sync worker: CULTURE_SYNC_ENABLED=false — không chạy theo lịch "
                "(vẫn trigger được tay qua API admin)."
            )
            return
        self._running = True
        self._next_run_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(
            seconds=config.CULTURE_SYNC_FIRST_RUN_DELAY_SECONDS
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


culture_sync_worker = CultureSyncWorker()
