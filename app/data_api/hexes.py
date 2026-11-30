"""H3 res 7/8 + gộp ngưỡng (BE 28, Docs §6.4).

- Ô H3 lấy từ centroid tỉnh (file DỮ LIỆU scripts/data/province_centroids.csv
  — tọa độ xấp xỉ công khai, chỉ để sinh ô mô phỏng; tọa độ KHÔNG BAO GIỜ
  được lưu vào fact_hex hay trả ra API).
- Mỗi tỉnh: 1 ô trung tâm res 7 + vòng 1 (7 ô); res 8 = 7 ô con của mỗi ô
  res 7 (49 ô). Số liệu chia theo trọng số cố định (trung tâm 40%, vòng
  10% mỗi ô) — xác định, không ngẫu nhiên theo lần chạy.
- Gộp ngưỡng: ô nào < 5 điểm HOẶC < 1.000 lượt thì gộp vào "Khác"
  (apply_threshold) — áp cho cả hexes lẫn breakdown.
"""

import hashlib
import sqlite3
from pathlib import Path

from . import labels

try:
    import h3
except ImportError:  # noqa: BLE001 - môi trường chưa cài h3
    h3 = None  # type: ignore[assignment]

CENTROIDS_CSV = labels.DATA_DIR / "province_centroids.csv"

_CENTER_WEIGHT = 0.4
_RING_WEIGHT = 0.1  # 6 ô vòng x 0.1 + trung tâm 0.4 = 1.0


def _require_h3() -> None:
    if h3 is None:
        raise RuntimeError(
            "Thư viện h3 chưa cài — chạy `pip install h3` (xem requirements.txt)."
        )


def load_centroids() -> dict[str, tuple[float, float]]:
    """province -> (lat, lng) từ file dữ liệu (cache trong module)."""
    if not hasattr(load_centroids, "_cache"):
        out: dict[str, tuple[float, float]] = {}
        import csv

        if CENTROIDS_CSV.exists():
            with open(CENTROIDS_CSV, newline="", encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    try:
                        out[row["province"]] = (float(row["lat"]), float(row["lng"]))
                    except (KeyError, ValueError):
                        continue
        load_centroids._cache = out  # type: ignore[attr-defined]
    return load_centroids._cache  # type: ignore[attr-defined]


def cells_for_province(province: str, res: int) -> list[tuple[str, float]]:
    """(h3_index, trọng số) của một tỉnh ở res 7 hoặc 8."""
    _require_h3()
    centroids = load_centroids()
    if province not in centroids:
        return []
    lat, lng = centroids[province]
    center = h3.latlng_to_cell(lat, lng, 7)
    if res == 7:
        ring = [center] + [c for c in h3.grid_disk(center, 1) if c != center]
        return [(c, _CENTER_WEIGHT if c == center else _RING_WEIGHT) for c in ring]
    if res == 8:
        out: list[tuple[str, float]] = []
        for parent, w in cells_for_province(province, 7):
            for child in sorted(h3.cell_to_children(parent, 8)):
                out.append((child, w / 7))
        return out
    raise ValueError(f"Không hỗ trợ res={res} (chỉ 7/8).")


def split_value(total: int, weights: list[float]) -> list[int]:
    """Chia số nguyên theo trọng số, giữ tổng đúng (phần dư về ô lớn nhất)."""
    if total <= 0 or not weights:
        return [0] * len(weights)
    raw = [total * w for w in weights]
    out = [int(x) for x in raw]
    rest = total - sum(out)
    if rest:
        biggest = max(range(len(weights)), key=lambda i: weights[i])
        out[biggest] += rest
    return out


def hash01(*parts: str) -> float:
    """Số giả ngẫu nhiên xác định trong [0, 1) từ các phần — ETL chạy lại
    cho cùng một ngày/tỉnh/loại vẫn ra cùng một số (đối soát được)."""
    digest = hashlib.sha256("|".join(parts).encode()).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def apply_threshold(
    rows: list[dict], min_venues: int, min_connections: int
) -> tuple[list[dict], dict]:
    """Gộp ngưỡng (Docs §6.4): dòng nào venues < min_venues HOẶC
    connections < min_connections thì gộp vào một dòng "other" duy nhất.

    Trả (rows_giữ_lại, other={connections, venues, grouped}).
    Dòng "other" không mang tọa độ/khóa chi tiết — chỉ có tổng.
    """
    kept: list[dict] = []
    other = {"connections": 0, "venues": 0, "grouped": 0}
    for row in rows:
        if row.get("venues", 0) < min_venues or row.get("connections", 0) < min_connections:
            other["connections"] += row.get("connections", 0)
            other["venues"] += row.get("venues", 0)
            other["grouped"] += 1
        else:
            kept.append(row)
    return kept, other


def cell_center_in_bbox(h3_index: str, bbox: tuple[float, float, float, float]) -> bool:
    """Ô có tâm nằm trong bbox (minLng, minLat, maxLng, maxLat) không?
    Chỉ dùng để LỌC ở server — tâm ô không bao giờ trả ra ngoài."""
    _require_h3()
    lat, lng = h3.cell_to_latlng(h3_index)
    min_lng, min_lat, max_lng, max_lat = bbox
    return min_lng <= lng <= max_lng and min_lat <= lat <= max_lat
