"""SQLite — kho dữ liệu nghiệp vụ duy nhất của backend (Plan §6).

Chỉ chứa dữ liệu nghiệp vụ: số liệu mạng lưới, tỉnh/thành + mức phủ sóng,
địa điểm/venue, định dạng quảng cáo, prompt + kết quả gợi ý, lead, tin nhắn
liên hệ, người dùng cuối. Case study và nội dung home KHÔNG nằm ở đây —
đã chuyển sang Strapi (Postgres).

Không có dữ liệu mẫu trong code: bảng được tạo rỗng khi khởi động; muốn có
dữ liệu để xem/kiểm thử thì nhập vào SQLite (xem scripts/import_csv.py).
Kho nào rỗng thì API tương ứng trả rỗng, giao diện hiện trạng thái rỗng.
"""

import datetime
import json
import logging
import os
import sqlite3
from pathlib import Path

from . import config

logger = logging.getLogger("awing.backend.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS network_stats (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    connections INTEGER,
    provinces INTEGER,
    chains INTEGER,
    venues INTEGER,
    engagement REAL,
    off_peak REAL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS provinces (
    -- Mức tương tác 1-5 theo đúng thang của trang mẫu Figma (bản đồ nhiệt
    -- Location Network): 1 Emerging, 2 Active, 3 Strong, 4 High, 5 Flagship.
    -- Tên tỉnh/thành dùng đúng nhãn trên bản đồ Figma (tiếng Anh, vd. Ha Noi,
    -- Ho Chi Minh) để Frontend khớp đúng từng ô trên lưới 10x15.
    province TEXT PRIMARY KEY,
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 5),
    venues INTEGER NOT NULL DEFAULT 0,
    -- R2-1 (BE 27): miền là THUỘC TÍNH CỦA TỈNH (dữ liệu, không hardcode
    -- trong code) — nguồn: scripts/data/provinces.csv, cột region.
    region TEXT
);

CREATE TABLE IF NOT EXISTS venue_types (
    type TEXT PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS locations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    area TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL,
    reach INTEGER,
    UNIQUE (name, city)
);

CREATE TABLE IF NOT EXISTS ad_formats (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    metric_label TEXT NOT NULL DEFAULT 'Engagement',
    metric_value REAL,
    duration_seconds INTEGER,
    description TEXT
);

CREATE TABLE IF NOT EXISTS city_stats (
    city TEXT PRIMARY KEY,
    reach INTEGER,
    engagements INTEGER,
    impressions_per_day INTEGER,
    -- Trung bình tháng (triệu) cho biểu đồ Reach vs Engagement ở Location
    -- Network. Tên thành phố giữ tiếng Việt để khớp prompt gợi ý.
    monthly_reach REAL,
    monthly_engagements REAL
);

CREATE TABLE IF NOT EXISTS directory (
    -- Thư mục Location Network theo trang mẫu Figma: chuỗi/hệ thống, không
    -- phải từng điểm lẻ. reach tính bằng triệu.
    name TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    subtitle TEXT NOT NULL DEFAULT '',
    locations INTEGER NOT NULL DEFAULT 0,
    reach REAL
);

CREATE TABLE IF NOT EXISTS industry_stats (
    industry TEXT PRIMARY KEY,
    engagement REAL,
    reach INTEGER,
    -- Tổng impressions (nghìn) cho biểu đồ Engagement by Industry.
    impressions INTEGER
);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    message TEXT,
    -- R1-2 (BE 11, LEAD-01): trường bắt buộc/tùy chọn + ẩn của lead form mới.
    company TEXT NOT NULL DEFAULT '',
    industry TEXT,
    brand TEXT,
    regions TEXT,  -- JSON: ["TP.HCM", "Hà Nội", ...]
    notes TEXT,
    consent_contact INTEGER NOT NULL DEFAULT 0,
    consent_marketing INTEGER NOT NULL DEFAULT 0,
    language TEXT NOT NULL DEFAULT 'vi',
    market TEXT NOT NULL DEFAULT 'vn',
    source TEXT,
    utm TEXT,  -- JSON: {"utm_source": ..., ...}
    turnstile_checked INTEGER NOT NULL DEFAULT 0,
    verified INTEGER NOT NULL DEFAULT 0,
    verified_at TEXT,
    -- R2-3 (BE 40): link sang tài khoản (1 transaction lúc chuyển đổi).
    -- BE 40c: link bằng Keycloak sub (UUID, dạng chuỗi) + email — BE
    -- không còn bảng users nên không còn FK id số nào nữa.
    converted_keycloak_sub TEXT,
    converted_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- OTP xác thực email (BE 12): mã chỉ lưu dạng hash, không lưu mã gốc.
CREATE TABLE IF NOT EXISTS lead_otps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads (id),
    code_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Nhật ký đồng ý theo mục đích (BE 11, Docs §6.2/§10): mỗi lần lead đồng
-- ý / rút lại đều ghi một dòng — pháp chế duyệt form trước phát hành.
CREATE TABLE IF NOT EXISTS lead_consents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads (id),
    purpose TEXT NOT NULL,  -- 'contact' | 'marketing'
    granted INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Hàng đợi đẩy CRM (BE 14): tác vụ nền trong tiến trình FastAPI xử lý dần,
-- retry theo cấp số nhân, tối đa 5 lần rồi đánh failed để xem lại tay.
CREATE TABLE IF NOT EXISTS crm_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lead_id INTEGER NOT NULL REFERENCES leads (id),
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT NOT NULL DEFAULT (datetime('now')),
    payload TEXT NOT NULL,  -- JSON: dữ liệu lead đẩy sang CRM
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Đăng ký nhận tin ở footer (FE 18). Double opt-in ở BE 17 (R1-4) — hiện
-- chỉ lưu email, trạng thái pending cho tới khi xác nhận.
CREATE TABLE IF NOT EXISTS newsletter_subscribers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    locale TEXT NOT NULL DEFAULT 'vi',
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | confirmed
    -- BE 17 double opt-in: token xác nhận chỉ lưu dạng hash.
    confirm_token_hash TEXT,
    confirm_token_created_at TEXT,
    confirmed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS contact_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Đăng ký sự kiện (BE 15): sự kiện nằm ở Strapi, chỉ lưu đăng ký ở đây.
-- event_slug là slug Strapi; event_title/start/end do FE gửi kèm để làm
-- email xác nhận + file .ics (backend không tự gọi Strapi để lấy lịch).
CREATE TABLE IF NOT EXISTS event_registrations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_slug TEXT NOT NULL,
    event_title TEXT,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT,
    consent INTEGER NOT NULL DEFAULT 0,
    locale TEXT NOT NULL DEFAULT 'vi',
    start_date TEXT,
    end_date TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Nộp CV (BE 16): file lưu ở thư mục uploads (xem config.UPLOADS_DIR),
-- DB chỉ giữ đường dẫn + tên gốc. Quét virus: GIẢ LẬP ở R1 (ghi log),
-- ClamAV thật chờ hạ tầng.
CREATE TABLE IF NOT EXISTS job_applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_slug TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT,
    cover_note TEXT,
    file_path TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    consent INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Hàng đợi chung cho CRM/HR (BE 15-16): kind = 'event_registration' |
-- 'job_application'. Worker CRM xử lý cùng vòng lặp với crm_jobs (BE 14).
CREATE TABLE IF NOT EXISTS crm_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    ref_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | sent | failed
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TEXT NOT NULL DEFAULT (datetime('now')),
    payload TEXT NOT NULL,  -- JSON
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- R2-3 (BE 36/40, LEAD-02): quyền mở khoá, key bằng email (không nằm
-- trong token — token đổi nhưng quyền còn, "Như lúc đã mở").
-- BẢN ĐỀ XUẤT: quyền chỉ tích luỹ — sửa profile không thu hồi quyền cũ
-- (chờ tran duyệt, xem app/accounts_service.py::seed_grants).
CREATE TABLE IF NOT EXISTS unlock_grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    dimension TEXT NOT NULL,  -- 'industry' | 'region' | 'format'
    value TEXT NOT NULL,
    source TEXT NOT NULL,  -- 'lead_form' | 'profile_patch' | 'registration'
    lead_id INTEGER REFERENCES leads (id),
    granted_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (email, dimension, value)
);

-- R2-3 (BE 41): view đã lưu — tên chốt là saved_views (khung Data API
-- gọi là lead_views). Key bằng email (BE 40c: không còn user_id nữa).
CREATE TABLE IF NOT EXISTS saved_views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    lead_id INTEGER REFERENCES leads (id),
    name TEXT,
    filters_json TEXT NOT NULL,  -- bộ lọc Data (thời gian/khu vực/loại/chỉ số)
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- R2-3 (BE 41-42): lịch sử truy cập Data API — append-only, key bằng
-- email để lịch sử nối liền qua chuyển đổi lead → user.
CREATE TABLE IF NOT EXISTS data_access_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    lead_id INTEGER REFERENCES leads (id),
    endpoint TEXT NOT NULL,
    filters_json TEXT,
    viewed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- R2-3 (BE 41-42): tài liệu đã xem/tải có gate.
CREATE TABLE IF NOT EXISTS document_views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    lead_id INTEGER REFERENCES leads (id),
    resource_type TEXT,
    resource_slug TEXT,
    viewed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- R2-3: đồng ý hợp nhất (thay lead_consents cho dữ liệu mới) — key bằng
-- email, append-only. lead_consents R1 giữ nguyên làm lịch sử. Trạng thái
-- đồng ý của một người là một, không tách lead/user.
CREATE TABLE IF NOT EXISTS consents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    purpose TEXT NOT NULL,  -- 'contact' | 'marketing'
    granted INTEGER NOT NULL,
    source TEXT,  -- 'lead_form' | 'account' | 'profile_patch'
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- R2-3: nhật ký chuyển đổi/link/xoá tài khoản (tách khỏi data_access_log).
CREATE TABLE IF NOT EXISTS identity_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_email TEXT NOT NULL,
    action TEXT NOT NULL,  -- 'account_created' | 'account_linked' | 'account_deleted'
    detail_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Pipeline tạo tài khoản tự động (BE 40b; BE 40c đổi user_id -> email +
-- keycloak_sub vì BE không còn bảng users): token kích hoạt chỉ lưu dạng
-- SHA-256 hash (như OTP + newsletter confirm), hết hạn sau
-- ACTIVATION_LINK_TTL_DAYS ngày, dùng 1 lần (used_at). Token gắn với
-- đúng 1 tài khoản (email + Keycloak sub) nên không kích hoạt hộ được.
CREATE TABLE IF NOT EXISTS account_activation_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    keycloak_sub TEXT,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- BE 40c: tombstone tài khoản đã xoá (DELETE /v1/me). BE JWT còn hạn vẫn
-- phải hết hiệu lực ngay sau khi xoá — kiểm tra bảng này trong
-- /v1/me/* (không còn bảng users để tra status). Xoá là cuối cùng: email
-- trong bảng này cũng chặn tạo lại tài khoản (pipeline + /v1/accounts +
-- OIDC callback đều từ chối 403 ACCOUNT_DELETED).
CREATE TABLE IF NOT EXISTS deleted_accounts (
    keycloak_sub TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    deleted_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS prompt_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS webhook_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'strapi',
    event TEXT NOT NULL,
    content_type TEXT,
    received_at TEXT NOT NULL DEFAULT (datetime('now')),
    payload TEXT
);

-- R2-1 — Data API + ETL mô phỏng (BE 27-38, Docs §6/§8.3, khung §0/§3).
-- Nguyên tắc lưu trữ (tran chốt 2026-11-30): mọi danh sách có thể thay đổi
-- (loại địa điểm, ngành, định dạng, tỉnh, nhãn metric...) là DỮ LIỆU trong
-- bảng dim/mapping — không hardcode tên/số lượng trong code. Thêm/bớt/sửa
-- giá trị = INSERT/UPDATE, không đổi schema/API. Chỉ đổi schema khi đổi
-- cấu trúc (thêm chiều, thêm chỉ số, đổi grain).

-- Nhãn hiển thị: mapping key -> label, MỘT chỗ duy nhất (vd connections ->
-- "Lượt tiếp cận"). Seed từ scripts/data/data_labels.csv (xem
-- app/data_api/labels.py::ensure_seed). Không có dòng seed thì label = key.
CREATE TABLE IF NOT EXISTS data_labels (
    dim TEXT NOT NULL,          -- 'metric' | 'venue_type' | 'province' | 'region' | ...
    code TEXT NOT NULL,         -- key ổn định, vd 'connections', 'Coffee'
    label_vi TEXT NOT NULL,
    label_en TEXT NOT NULL,
    PRIMARY KEY (dim, code)
);

-- Alias tên vùng miền lead nhập (FE REGIONS: "TP.HCM", "Hà Nội", ...) ->
-- province code. Seed từ scripts/data/province_aliases.csv.
CREATE TABLE IF NOT EXISTS province_aliases (
    alias TEXT PRIMARY KEY,
    province TEXT NOT NULL
);

-- Bảng tổng hợp theo ngày (BE 27). Grain: 1 dòng = 1 ngày x 1 tỉnh x
-- 1 loại địa điểm. source='simulated' (ETL mô phỏng R2) — khi có DWH thật,
-- ETL thật ghi source='dwh' vào cùng bảng (điểm thay, không đổi API).
CREATE TABLE IF NOT EXISTS fact_daily_metrics (
    date TEXT NOT NULL,         -- YYYY-MM-DD (Asia/Ho_Chi_Minh)
    province TEXT NOT NULL,     -- key trong bảng provinces
    venue_type TEXT NOT NULL,   -- key trong bảng venue_types
    connections INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    venues INTEGER NOT NULL DEFAULT 0,
    partners INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'simulated',
    PRIMARY KEY (date, province, venue_type)
);

CREATE TABLE IF NOT EXISTS agg_national_daily (
    date TEXT PRIMARY KEY,
    connections INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    venues INTEGER NOT NULL DEFAULT 0,
    partners INTEGER NOT NULL DEFAULT 0,
    provinces_covered INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'simulated'
);

-- Ô H3 đã gộp ngưỡng (BE 28). Chỉ lưu h3_index + số liệu — KHÔNG BAO GIỜ
-- lưu/trả tọa độ thô từng điểm (Docs §6.4).
CREATE TABLE IF NOT EXISTS fact_hex (
    date TEXT NOT NULL,
    res INTEGER NOT NULL,       -- 7 | 8
    h3_index TEXT NOT NULL,
    province TEXT NOT NULL,
    connections INTEGER NOT NULL DEFAULT 0,
    venues INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'simulated',
    PRIMARY KEY (date, res, h3_index)
);

-- Lịch sử chạy ETL + đối soát (BE 29-30).
CREATE TABLE IF NOT EXISTS etl_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date TEXT NOT NULL,     -- YYYY-MM-DD (ngày chạy, Asia/Ho_Chi_Minh)
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,       -- running | ok | failed | reconcile_failed
    rows_facts INTEGER,
    rows_hex INTEGER,
    reconcile_json TEXT,        -- JSON kết quả đối soát (BE 30)
    error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Job xuất file (BE 37-38). File thật nằm trong EXPORTS_DIR, DB chỉ giữ
-- tên file; link tải có chữ ký HMAC + hết hạn 7 ngày.
CREATE TABLE IF NOT EXISTS export_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'data',  -- 'data' (BE 37) | 'report' (BE 38)
    owner_key TEXT NOT NULL,    -- email (account) hoặc 'lead:<id>'
    tier TEXT NOT NULL,         -- 'lead' | 'account'
    format TEXT NOT NULL,       -- 'csv' | 'xlsx' | 'pdf'
    params_json TEXT NOT NULL,  -- bộ lọc đã chốt ở server
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | processing | done | failed
    file_name TEXT,
    file_path TEXT,
    email TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    done_at TEXT
);
"""


def connect() -> sqlite3.Connection:
    path = Path(config.DATABASE_PATH)
    if path.parent != Path("."):
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _table_sql(conn: sqlite3.Connection, table: str) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row[0] if row else ""


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return _table_sql(conn, table) != ""


def _drop_column(conn: sqlite3.Connection, table: str, col: str) -> None:
    """Bỏ 1 cột (SQLite ≥ 3.35). DROP COLUMN thất bại khi cột còn nằm
    trong index — DROP INDEX liên quan trước. Cột không tồn tại thì
    không làm gì; lỗi khác thì chỉ ghi log (không chặn khởi động)."""
    if not _table_exists(conn, table) or col not in _columns(conn, table):
        return
    for row in conn.execute(
        "SELECT name, sql FROM sqlite_master "
        "WHERE type = 'index' AND tbl_name = ?",
        (table,),
    ).fetchall():
        if row["sql"] and col in row["sql"]:
            conn.execute(f'DROP INDEX IF EXISTS "{row["name"]}"')
    try:
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    except sqlite3.Error:
        logger.warning(
            "Không bỏ được cột %s.%s (giữ lại, code không dùng tới)",
            table,
            col,
            exc_info=True,
        )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate(conn: sqlite3.Connection) -> None:
    """Nâng cấp database đã có từ schema cũ lên schema mới (idempotent).

    Chỉ chạy khi bảng đã tồn tại với hình dạng cũ — database mới tạo thẳng
    schema mới nên các bước này không làm gì.
    """
    # provinces: level 'low'/'medium'/'high' (TEXT) -> 1-5 (INTEGER).
    if "'low'" in _table_sql(conn, "provinces"):
        conn.executescript(
            """
            CREATE TABLE provinces_new (
                province TEXT PRIMARY KEY,
                level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 5),
                venues INTEGER NOT NULL DEFAULT 0,
                region TEXT
            );
            INSERT INTO provinces_new (province, level, venues)
            SELECT province,
                CASE level WHEN 'low' THEN 1 WHEN 'medium' THEN 3
                          WHEN 'high' THEN 5 ELSE 3 END,
                venues FROM provinces;
            DROP TABLE provinces;
            ALTER TABLE provinces_new RENAME TO provinces;
            """
        )
    # R2-1: provinces.region (miền là thuộc tính của tỉnh — dữ liệu).
    if "region" not in _columns(conn, "provinces"):
        conn.execute("ALTER TABLE provinces ADD COLUMN region TEXT")
    # directory: từng điểm lẻ (name, category, venues) -> chuỗi/hệ thống
    # (name, category, subtitle, locations, reach). Dữ liệu cũ không map
    # được sang hình dạng mới nên bảng dựng lại rỗng — nhập lại từ CSV.
    if "subtitle" not in _columns(conn, "directory"):
        conn.executescript(
            """
            DROP TABLE directory;
            CREATE TABLE directory (
                name TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                subtitle TEXT NOT NULL DEFAULT '',
                locations INTEGER NOT NULL DEFAULT 0,
                reach REAL
            );
            """
        )
    # Thêm cột mới vào hai bảng còn lại (ADD COLUMN an toàn, không mất dữ liệu).
    if "impressions" not in _columns(conn, "industry_stats"):
        conn.execute("ALTER TABLE industry_stats ADD COLUMN impressions INTEGER")
    for col in ("monthly_reach", "monthly_engagements"):
        if col not in _columns(conn, "city_stats"):
            conn.execute(f"ALTER TABLE city_stats ADD COLUMN {col} REAL")
    # ad_formats: mô tả hiển thị trên thẻ format (Figma Advertisers).
    if "description" not in _columns(conn, "ad_formats"):
        conn.execute("ALTER TABLE ad_formats ADD COLUMN description TEXT")
    # leads: cột mới của lead form R1-2 (BE 11). Database cũ (message bắt
    # buộc) vẫn giữ message cũ; cột company có DEFAULT '' nên không vỡ.
    lead_cols = {
        "company": "TEXT NOT NULL DEFAULT ''",
        "industry": "TEXT",
        "brand": "TEXT",
        "regions": "TEXT",
        "notes": "TEXT",
        "consent_contact": "INTEGER NOT NULL DEFAULT 0",
        "consent_marketing": "INTEGER NOT NULL DEFAULT 0",
        "language": "TEXT NOT NULL DEFAULT 'vi'",
        "market": "TEXT NOT NULL DEFAULT 'vn'",
        "source": "TEXT",
        "utm": "TEXT",
        "turnstile_checked": "INTEGER NOT NULL DEFAULT 0",
        "verified": "INTEGER NOT NULL DEFAULT 0",
        "verified_at": "TEXT",
    }
    existing = _columns(conn, "leads")
    for col, ddl in lead_cols.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE leads ADD COLUMN {col} {ddl}")
    if "message" in existing:
        # message ở DB cũ là NOT NULL không DEFAULT — router mới luôn INSERT
        # kèm message ("" khi không có) nên không vỡ ràng buộc này; DB mới
        # tạo thẳng message NULL được.
        pass
    # newsletter_subscribers: double opt-in (BE 17) — token xác nhận chỉ
    # lưu dạng hash, kèm thời điểm tạo token để hết hạn sau 7 ngày.
    sub_cols = {
        "confirm_token_hash": "TEXT",
        "confirm_token_created_at": "TEXT",
        "confirmed_at": "TEXT",
    }
    existing_sub = _columns(conn, "newsletter_subscribers")
    for col, ddl in sub_cols.items():
        if col not in existing_sub:
            conn.execute(
                f"ALTER TABLE newsletter_subscribers ADD COLUMN {col} {ddl}"
            )
    # BE 40c: BỎ bảng users + user_identities — Keycloak làm hết identity,
    # BE không lưu user nữa. Thứ tự bắt buộc:
    #   1. Thêm leads.converted_keycloak_sub rồi backfill từ OIDC sub
    #      (user_identities provider='oidc') trước khi drop — link lead →
    #      tài khoản giữ lại được bằng sub; user chỉ có Google/mật khẩu
    #      (không có OIDC sub) thì link lại bằng email sau này.
    #   2. ARCHIVE toàn bộ users (+ identities) ra file JSON local
    #      (exports/users-backup-<ngày>.json, gitignored) — gồm cả hash
    #      argon2id để sau này import sang Keycloak được (Keycloak đọc
    #      được hash argon2). Rồi mới DROP 2 bảng.
    #   3. Bỏ cột user_id (INTEGER, không chứa được sub UUID) khỏi các
    #      bảng key bằng email; bỏ leads.converted_account_id; dựng lại
    #      bảng account_activation_tokens theo shape mới (email +
    #      keycloak_sub — token cũ bỏ vì chưa có link nào phát hành thật).
    #   DROP COLUMN của SQLite thất bại khi cột còn nằm trong index — phải
    #   DROP INDEX liên quan trước (xem _drop_column).
    # DB trống/mới: bảng users không tồn tại nên bước này không làm gì.
    if _table_exists(conn, "users"):
        if "converted_keycloak_sub" not in _columns(conn, "leads"):
            conn.execute(
                "ALTER TABLE leads ADD COLUMN converted_keycloak_sub TEXT"
            )
        if (
            "converted_account_id" in _columns(conn, "leads")
            and _table_exists(conn, "user_identities")
        ):
            conn.execute(
                "UPDATE leads SET converted_keycloak_sub = "
                "(SELECT i.provider_sub FROM user_identities i "
                "WHERE i.provider = 'oidc' AND i.user_id = "
                "leads.converted_account_id) "
                "WHERE converted_account_id IS NOT NULL "
                "AND converted_keycloak_sub IS NULL"
            )
        users = [
            dict(r) for r in conn.execute("SELECT * FROM users").fetchall()
        ]
        identities: list[dict] = []
        if _table_exists(conn, "user_identities"):
            identities = [
                dict(r)
                for r in conn.execute("SELECT * FROM user_identities").fetchall()
            ]
        by_user: dict[int, list[dict]] = {}
        for ident in identities:
            by_user.setdefault(ident.get("user_id"), []).append(ident)
        archive = {
            "archived_at": datetime.datetime.now(
                datetime.timezone.utc
            ).isoformat(),
            "reason": "BE 40c: bo bang users + user_identities, Keycloak lam identity",
            "users": [
                {**u, "identities": by_user.get(u.get("id"), [])}
                for u in users
            ],
        }
        exports_dir = Path(config.EXPORTS_DIR)
        exports_dir.mkdir(parents=True, exist_ok=True)
        # Minor 11: file archive chứa PII + hash mật khẩu → ghi với quyền
        # 0o600 (chỉ owner đọc), stamp tới giây để 2 lần archive cùng
        # ngày không ghi đè nhau (trước đây chỉ tới ngày).
        stamp = datetime.datetime.now(datetime.UTC).strftime(
            "%Y-%m-%d-%H%M%S"
        )
        archive_path = exports_dir / f"users-backup-{stamp}.json"
        fd = os.open(archive_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(
                fd,
                json.dumps(archive, ensure_ascii=False, indent=2).encode("utf-8"),
            )
        finally:
            os.close(fd)
        logger.info(
            "Migration BE 40c: archive %d user (%d identities) -> %s",
            len(users),
            len(identities),
            archive_path,
        )
        conn.execute("DROP TABLE IF EXISTS user_identities")
        conn.execute("DROP TABLE IF EXISTS users")
    # leads: link chuyển đổi bằng Keycloak sub (ADD COLUMN an toàn).
    if "converted_keycloak_sub" not in _columns(conn, "leads"):
        conn.execute(
            "ALTER TABLE leads ADD COLUMN converted_keycloak_sub TEXT"
        )
    if "converted_at" not in _columns(conn, "leads"):
        conn.execute("ALTER TABLE leads ADD COLUMN converted_at TEXT")
    # Bỏ cột user_id khỏi các bảng key bằng email + cột converted_account_id
    # cũ của leads (không chứa được sub UUID, không còn dùng).
    for table, col in (
        ("unlock_grants", "user_id"),
        ("saved_views", "user_id"),
        ("data_access_log", "user_id"),
        ("document_views", "user_id"),
        ("newsletter_subscribers", "user_id"),
        ("contact_messages", "user_id"),
        ("event_registrations", "user_id"),
        ("job_applications", "user_id"),
        ("leads", "converted_account_id"),
    ):
        _drop_column(conn, table, col)
    # account_activation_tokens: shape cũ có user_id INTEGER REFERENCES
    # users (id) — dựng lại theo shape mới (email + keycloak_sub). Token
    # cũ bỏ: chưa có link kích hoạt nào phát hành thật trước BE 40c.
    if "user_id" in _columns(conn, "account_activation_tokens"):
        conn.execute("DROP TABLE account_activation_tokens")
        conn.execute(
            """
            CREATE TABLE account_activation_tokens (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL,
                keycloak_sub TEXT,
                token_hash TEXT NOT NULL UNIQUE,
                expires_at TEXT NOT NULL,
                used_at TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        # _migrate TRƯỚC khi tạo index: migration BE 40c DROP COLUMN
        # (cần DROP INDEX liên quan trước) nên index phải tạo sau.
        _migrate(conn)
        # Index cho các cột hay tra cứu (dedupe/verify): không có index thì
        # mỗi lần verify OTP, dedupe lead/event đều quét toàn bảng.
        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_leads_email ON leads (email);
            CREATE INDEX IF NOT EXISTS idx_lead_otps_lead_id ON lead_otps (lead_id);
            CREATE INDEX IF NOT EXISTS idx_event_registrations_slug_email
                ON event_registrations (event_slug, email);
            CREATE INDEX IF NOT EXISTS idx_fact_date
                ON fact_daily_metrics (date);
            CREATE INDEX IF NOT EXISTS idx_fact_province
                ON fact_daily_metrics (province);
            CREATE INDEX IF NOT EXISTS idx_hex_date_res
                ON fact_hex (date, res);
            CREATE INDEX IF NOT EXISTS idx_export_owner_created
                ON export_jobs (owner_key, created_at);
            CREATE INDEX IF NOT EXISTS idx_etl_runs_date
                ON etl_runs (run_date);
            CREATE INDEX IF NOT EXISTS idx_unlock_grants_email
                ON unlock_grants (email);
            CREATE INDEX IF NOT EXISTS idx_saved_views_email
                ON saved_views (email);
            CREATE INDEX IF NOT EXISTS idx_data_access_log_email
                ON data_access_log (email, viewed_at);
            CREATE INDEX IF NOT EXISTS idx_document_views_email
                ON document_views (email, viewed_at);
            CREATE INDEX IF NOT EXISTS idx_consents_email
                ON consents (email, purpose, created_at);
            CREATE INDEX IF NOT EXISTS idx_leads_converted
                ON leads (converted_keycloak_sub);
            CREATE INDEX IF NOT EXISTS idx_activation_tokens_hash
                ON account_activation_tokens (token_hash);
            CREATE INDEX IF NOT EXISTS idx_deleted_accounts_email
                ON deleted_accounts (email);
            """
        )
        # R2-1: seed bảng lookup (nhãn, alias, region) từ file dữ liệu
        # scripts/data/*.csv — idempotent, thiếu file thì bỏ qua.
        from .data_api import labels as _labels

        _labels.ensure_seed(conn)
        conn.commit()
    finally:
        conn.close()


def get_conn():
    """FastAPI dependency: một connection SQLite cho mỗi request."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()
