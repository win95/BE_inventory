"""Ma trận mở khoá + giới hạn tầng cho Data API (BE 36, Docs §6.3/§8.3).

Dời nguyên từ app/data_api/policy.py (wave 1A; file cũ đã xóa ở
wave 3C). Không đổi 1 giá trị ma trận nào.

BẢN ĐỀ XUẤT, CHỜ DUYỆT (D-R2-01 — tran để sau, 2026-11-30): mọi giá trị
quyền dưới đây nằm ở MỘT chỗ duy nhất là module này. Khi tran duyệt sửa
ma trận, chỉ sửa các hằng ở đây — không sửa router, không sửa query.
Cơ chế kiểm tra quyền (permissions/data.py) và mọi endpoint đều đọc từ đây.

Tầng (suy ra từ token ở server, KHÔNG BAO GIỜ lấy từ param client):
- "guest": không token.
- "lead": JWT type=lead sau OTP. Có 2 cờ con (không loại trừ nhau):
  "lead_industry" khi lead.industry đã điền, "lead_region" khi
  lead.regions đã điền (vùng đã chọn).
- "account": JWT người dùng (Google JWT hiện tại không có claim "type"
  nên coi token có "sub" là account — xem dependencies/auth.py).
"""

from ..core import config as _config

# --- Giới hạn cửa sổ thời gian theo tầng (ngày) ---------------------------
# Ma trận §6.3: Khách 30 ngày, Lead 90 ngày, Tài khoản 90 ngày ("Có").
# Tài khoản để 365 ngày: ma trận chỉ nêu "có 90 ngày" mà không cấm dài hơn;
# 365 để thẻ "Mỗi tháng" (12 tháng liên tiếp, mockup Mạng lưới tiếp cận)
# chạy được cho Tài khoản. Tầng nào được xem 12 tháng vẫn CHƯA CHỐT
# (khung §12.4) — khi chốt, chỉ đổi số này.
MAX_DAYS = {"guest": 30, "lead": 90, "account": 365}

# --- Ngưỡng gộp (Docs §6.4) ----------------------------------------------
# Ô nào có ít hơn 5 điểm HOẶC ít hơn 1.000 lượt thì gộp vào "Khác".
THRESHOLD_MIN_VENUES = 5
THRESHOLD_MIN_CONNECTIONS = 1000

# --- Chỉ số: tầng tối thiểu để xem ---------------------------------------
# M1-M4 (connections, venues, partners) + dẫn xuất: Khách.
# M5 views: Khách — quyết định tran 2026-12-07 (mở views cho cả 3 tầng,
# guest/lead/account đều xem được; đảo ngược quyết định khóa 2026-12-04
# và ma trận cũ "views = lead"). Phân biệt tầng còn lại ở cửa sổ tối đa
# (guest 30 / lead 90 / account 365 ngày) và các chiều khóa riêng
# (venue_type, industry/format, hexes).
# connections_per_venue: Lead.
METRIC_MIN_TIER = {
    "connections": "guest",
    "venues": "guest",
    "partners": "guest",
    "views": "guest",
    "connections_per_venue": "lead",
    "growth_pct": "guest",
    "share_pct": "guest",
}

# Cột SQL tương ứng cho chỉ số cơ sở (whitelist duy nhất — query chỉ được
# dùng các cột này, không bao giờ ghép tên cột từ input client).
METRIC_COLUMNS = {
    "connections": "connections",
    "views": "views",
    "venues": "venues",
    "partners": "partners",
}

# Chỉ số dẫn xuất — không có SQL tổng hợp trực tiếp nên không truy vấn
# được như metric cơ sở: growth_pct chỉ là trường tính sau trong
# snapshot, share_pct chỉ là trường tính sau trong từng row
# breakdown/hexes. normalize_metric từ chối ở tầng param (-> 400)
# thay vì để _METRIC_SQL KeyError -> 500 ở tầng query.
DERIVED_METRICS = frozenset({"growth_pct", "share_pct"})

# --- Breakdown: tầng tối thiểu theo chiều --------------------------------
# Ma trận §6.3: loại địa điểm = Lead; tỉnh = Khách; ngành/định dạng =
# Lead+Ngành (ngành đã chọn). Miền là rollup thô hơn tỉnh nên Khách được xem.
BREAKDOWN_MIN_TIER = {
    "venue_type": "lead",
    "province": "guest",
    "region": "guest",
    "industry": "lead_industry",
    "format": "lead_industry",
}

# --- Hexes: tầng tối thiểu theo res --------------------------------------
# Ma trận §6.3: Khách chỉ theo tỉnh; H3 res 7 = Lead toàn quốc;
# H3 res 8 = Lead+Khu vực (trong khu vực đã chọn). Tài khoản "Như lúc đã
# mở": res 7 toàn quốc; res 8 cần khoanh vùng bằng region hoặc province
# (xem hex_res8_requires_scope — luật nằm ở đây, không ở router).
HEX_MIN_TIER = {7: "lead", 8: "lead_region"}


def hex_res8_requires_scope(tier: str) -> bool:
    """Account xin H3 res 8 có phải kèm region hoặc province không."""
    return tier == "account"

# --- Xuất file: hạn mức theo ngày (ma trận §6.3) --------------------------
# Lấy từ config (EXPORT_DAILY_LIMIT_LEAD/ACCOUNT) để đổi bằng env.
EXPORT_DAILY_LIMIT = {
    "lead": _config.EXPORT_DAILY_LIMIT_LEAD,
    "account": _config.EXPORT_DAILY_LIMIT_ACCOUNT,
}

_TIER_RANK = {"guest": 0, "lead": 1, "account": 2}


def tier_rank(tier: str) -> int:
    return _TIER_RANK.get(tier, 0)


def max_days(tier: str) -> int:
    """Cửa sổ tối đa (ngày) của tầng. Không có hardcode 90 ở query."""
    return MAX_DAYS.get(tier, MAX_DAYS["guest"])


def metric_min_tier(metric: str) -> str:
    return METRIC_MIN_TIER.get(metric, "lead")


def metric_allowed(tier: str, metric: str) -> bool:
    """Tầng có được xem chỉ số này không — kiểm tra lặng (không log,
    không raise). Dùng cho snapshot: guest ẩn views là hành vi thường
    (mọi request snapshot của guest), ghi [DATA_API_DENY] mỗi lần sẽ ồn
    log; các endpoint khác vẫn dùng check_metric (raise + log)."""
    return tier_rank(tier) >= tier_rank(metric_min_tier(metric))


def breakdown_min_tier(by: str) -> str:
    return BREAKDOWN_MIN_TIER.get(by, "lead")
