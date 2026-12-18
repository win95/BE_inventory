-- Contract đọc/ghi BE (schema awing). Pipeline/DWH populate fact/MV; BE không ETL.
-- Dev: mount vào be-db init. Prod: platform apply DDL; BE không chạy lúc boot.

CREATE SCHEMA IF NOT EXISTS awing;
SET search_path TO awing, public;

-- === Dim / lookup ===

CREATE TABLE IF NOT EXISTS provinces (
    province TEXT PRIMARY KEY,
    level INTEGER NOT NULL CHECK (level BETWEEN 1 AND 5),
    venues INTEGER NOT NULL DEFAULT 0,
    region TEXT
);

CREATE TABLE IF NOT EXISTS venue_types (
    type TEXT PRIMARY KEY,
    count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ad_formats (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    metric_label TEXT NOT NULL DEFAULT 'Engagement',
    metric_value DOUBLE PRECISION,
    duration_seconds INTEGER,
    description TEXT
);

CREATE TABLE IF NOT EXISTS industry_stats (
    industry TEXT PRIMARY KEY,
    engagement DOUBLE PRECISION,
    reach INTEGER,
    impressions INTEGER
);

CREATE TABLE IF NOT EXISTS data_labels (
    dim TEXT NOT NULL,
    code TEXT NOT NULL,
    label_vi TEXT NOT NULL,
    label_en TEXT NOT NULL,
    PRIMARY KEY (dim, code)
);

CREATE TABLE IF NOT EXISTS province_aliases (
    alias TEXT PRIMARY KEY,
    province TEXT NOT NULL
);

-- Ánh xạ miền 3 miền (Bac/Trung/Nam, theo /v1/meta) -> tên miền địa lý
-- của ACM (region_name trong acm_province_daily, vd "Đông Nam Bộ").
-- Dùng để resolve filter region -> mã tỉnh: tên địa lý là DATA (seed
-- từ scripts/data/region_mappings.csv), không hardcode trong code.
-- Đã kiểm chứng 2026-12-08 trên meta staging (34 tỉnh): Bắc =
-- Đông Bắc Bộ 5 + Tây Bắc Bộ 4 + Đồng bằng sông Hồng 6 = 15;
-- Trung = Bắc Trung Bộ 5 + Duyên hải Nam Trung Bộ 4 + Tây Nguyên 2 = 11;
-- Nam = Đông Nam Bộ 3 + Đồng bằng sông Cửu Long 5 = 8 — khớp số
-- provinces của breakdown by=region (15/8/11).
CREATE TABLE IF NOT EXISTS region_mappings (
    region TEXT NOT NULL,
    region_name TEXT NOT NULL,
    PRIMARY KEY (region, region_name)
);

-- === Facts (pipeline ghi) ===

CREATE TABLE IF NOT EXISTS fact_daily_metrics (
    date DATE NOT NULL,
    province TEXT NOT NULL,
    venue_type TEXT NOT NULL,
    connections INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    venues INTEGER NOT NULL DEFAULT 0,
    partners INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'dwh',
    PRIMARY KEY (date, province, venue_type)
);

CREATE TABLE IF NOT EXISTS agg_national_daily (
    date DATE PRIMARY KEY,
    connections INTEGER NOT NULL DEFAULT 0,
    views INTEGER NOT NULL DEFAULT 0,
    venues INTEGER NOT NULL DEFAULT 0,
    partners INTEGER NOT NULL DEFAULT 0,
    provinces_covered INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'dwh'
);

CREATE TABLE IF NOT EXISTS fact_hex (
    date DATE NOT NULL,
    res INTEGER NOT NULL,
    h3_index TEXT NOT NULL,
    province TEXT NOT NULL,
    connections INTEGER NOT NULL DEFAULT 0,
    venues INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'dwh',
    PRIMARY KEY (date, res, h3_index)
);

CREATE INDEX IF NOT EXISTS idx_fact_date_province_venue
    ON fact_daily_metrics (date, province, venue_type);
CREATE INDEX IF NOT EXISTS idx_fact_date_venue ON fact_daily_metrics (date, venue_type);
CREATE INDEX IF NOT EXISTS idx_hex_date_res_province ON fact_hex (date, res, province);
CREATE INDEX IF NOT EXISTS idx_provinces_region ON provinces (region);
CREATE INDEX IF NOT EXISTS idx_agg_national_daily_date ON agg_national_daily (date);

-- === Nghiệp vụ BE (ghi) ===

CREATE TABLE IF NOT EXISTS leads (
    id SERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    message TEXT,
    company TEXT NOT NULL DEFAULT '',
    industry TEXT,
    industries TEXT,
    brand TEXT,
    regions TEXT,
    notes TEXT,
    consent_contact INTEGER NOT NULL DEFAULT 0,
    consent_marketing INTEGER NOT NULL DEFAULT 0,
    language TEXT NOT NULL DEFAULT 'vi',
    market TEXT NOT NULL DEFAULT 'vn',
    source TEXT,
    utm TEXT,
    turnstile_checked INTEGER NOT NULL DEFAULT 0,
    verified INTEGER NOT NULL DEFAULT 0,
    verified_at TIMESTAMPTZ,
    converted_keycloak_sub TEXT,
    converted_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS lead_otps (
    id SERIAL PRIMARY KEY,
    lead_id INTEGER NOT NULL REFERENCES leads (id),
    code_hash TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS lead_consents (
    id SERIAL PRIMARY KEY,
    lead_id INTEGER NOT NULL REFERENCES leads (id),
    purpose TEXT NOT NULL,
    granted INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS crm_jobs (
    id SERIAL PRIMARY KEY,
    lead_id INTEGER NOT NULL REFERENCES leads (id),
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    payload TEXT NOT NULL,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS newsletter_subscribers (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    locale TEXT NOT NULL DEFAULT 'vi',
    status TEXT NOT NULL DEFAULT 'pending',
    confirm_token_hash TEXT,
    confirm_token_created_at TIMESTAMPTZ,
    confirmed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS contact_messages (
    id SERIAL PRIMARY KEY,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS event_registrations (
    id SERIAL PRIMARY KEY,
    event_slug TEXT NOT NULL,
    event_title TEXT,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT,
    consent INTEGER NOT NULL DEFAULT 0,
    locale TEXT NOT NULL DEFAULT 'vi',
    start_date TEXT,
    end_date TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS job_applications (
    id SERIAL PRIMARY KEY,
    job_slug TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT,
    cover_note TEXT,
    file_path TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    consent INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS crm_outbox (
    id SERIAL PRIMARY KEY,
    kind TEXT NOT NULL,
    ref_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_retry_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    payload TEXT NOT NULL,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS unlock_grants (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    dimension TEXT NOT NULL,
    value TEXT NOT NULL,
    source TEXT NOT NULL,
    lead_id INTEGER REFERENCES leads (id),
    granted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (email, dimension, value)
);

CREATE TABLE IF NOT EXISTS saved_views (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    lead_id INTEGER REFERENCES leads (id),
    name TEXT,
    filters_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS data_access_log (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    lead_id INTEGER REFERENCES leads (id),
    endpoint TEXT NOT NULL,
    filters_json TEXT,
    viewed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS document_views (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    lead_id INTEGER REFERENCES leads (id),
    resource_type TEXT,
    resource_slug TEXT,
    viewed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS consents (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    purpose TEXT NOT NULL,
    granted INTEGER NOT NULL,
    source TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS identity_audit (
    id SERIAL PRIMARY KEY,
    actor_email TEXT NOT NULL,
    action TEXT NOT NULL,
    detail_json TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS account_activation_tokens (
    id SERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    keycloak_sub TEXT,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS deleted_accounts (
    keycloak_sub TEXT PRIMARY KEY,
    email TEXT NOT NULL,
    deleted_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS webhook_events (
    id SERIAL PRIMARY KEY,
    source TEXT NOT NULL DEFAULT 'strapi',
    event TEXT NOT NULL,
    content_type TEXT,
    received_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    payload TEXT
);

CREATE TABLE IF NOT EXISTS export_jobs (
    id SERIAL PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'data',
    owner_key TEXT NOT NULL,
    tier TEXT NOT NULL,
    format TEXT NOT NULL,
    params_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    file_name TEXT,
    file_path TEXT,
    email TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    done_at TIMESTAMPTZ
);
-- === ACM sync (Phase 1.5) — bảng đồng bộ từ ACMBASE_URL ===
-- API /v1 chỉ đọc DATABASE_URL; AcmSyncWorker kéo dữ liệu từ 7 function
-- reporting.* trên ACM về các bảng này (xem docs: dong-bo-acm-ve-app-db.md).
-- DB đã tồn tại: chạy tay 1 lần `psql "$DATABASE_URL" -f db/awing_schema.sql`
-- (toàn bộ CREATE TABLE IF NOT EXISTS nên chạy lại an toàn).
-- business_category / mien NULL phía function (= "chưa có nhãn" /
-- "chưa xác định tỉnh") được sync ghi '' vì khóa chính không chứa NULL;
-- API map '' lại thành NULL khi trả về.

CREATE TABLE IF NOT EXISTS acm_timeseries_daily (
    period_date DATE PRIMARY KEY,
    views BIGINT NOT NULL DEFAULT 0,
    avg_views_per_day DOUBLE PRECISION NOT NULL DEFAULT 0,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS acm_province_daily (
    day DATE NOT NULL,
    province_code TEXT NOT NULL,
    province_name TEXT NOT NULL,
    region_name TEXT,
    mien TEXT,
    views BIGINT NOT NULL DEFAULT 0,
    avg_views_per_day DOUBLE PRECISION NOT NULL DEFAULT 0,
    places BIGINT NOT NULL DEFAULT 0,
    partners BIGINT NOT NULL DEFAULT 0,
    top_categories TEXT,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (day, province_code)
);
CREATE INDEX IF NOT EXISTS idx_acm_province_daily_province_day
    ON acm_province_daily (province_code, day);

CREATE TABLE IF NOT EXISTS acm_category_daily (
    day DATE NOT NULL,
    business_category TEXT NOT NULL DEFAULT '',
    places BIGINT NOT NULL DEFAULT 0,
    partners BIGINT NOT NULL DEFAULT 0,
    views BIGINT NOT NULL DEFAULT 0,
    avg_views_per_day DOUBLE PRECISION NOT NULL DEFAULT 0,
    views_share_pct DOUBLE PRECISION,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (day, business_category)
);

-- Joint tỉnh x loại theo ngày (2026-12-17), nguồn fn_reach_by_category(d, d, province).
CREATE TABLE IF NOT EXISTS acm_province_category_daily (
    day DATE NOT NULL,
    province_code TEXT NOT NULL,
    business_category TEXT NOT NULL DEFAULT '',
    places BIGINT NOT NULL DEFAULT 0,
    partners BIGINT NOT NULL DEFAULT 0,
    views BIGINT NOT NULL DEFAULT 0,
    avg_views_per_day DOUBLE PRECISION NOT NULL DEFAULT 0,
    views_share_pct DOUBLE PRECISION,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (day, province_code, business_category)
);
CREATE INDEX IF NOT EXISTS idx_acm_province_category_daily_cat_day
    ON acm_province_category_daily (business_category, day);

CREATE TABLE IF NOT EXISTS acm_mien_daily (
    day DATE NOT NULL,
    mien TEXT NOT NULL DEFAULT '',
    views BIGINT NOT NULL DEFAULT 0,
    avg_views_per_day DOUBLE PRECISION NOT NULL DEFAULT 0,
    places BIGINT NOT NULL DEFAULT 0,
    provinces INTEGER NOT NULL DEFAULT 0,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (day, mien)
);

CREATE TABLE IF NOT EXISTS acm_places_category_mien (
    day DATE NOT NULL,
    business_category TEXT NOT NULL DEFAULT '',
    mien TEXT NOT NULL DEFAULT '',
    places BIGINT NOT NULL DEFAULT 0,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (day, business_category, mien)
);

CREATE TABLE IF NOT EXISTS acm_kpi_window (
    window_days INTEGER NOT NULL,
    as_of DATE NOT NULL,
    province_code TEXT NOT NULL DEFAULT '',
    views BIGINT NOT NULL DEFAULT 0,
    views_prev BIGINT NOT NULL DEFAULT 0,
    views_change_pct DOUBLE PRECISION,
    avg_views_per_day DOUBLE PRECISION NOT NULL DEFAULT 0,
    views_per_minute DOUBLE PRECISION NOT NULL DEFAULT 0,
    places BIGINT NOT NULL DEFAULT 0,
    places_prev BIGINT NOT NULL DEFAULT 0,
    partners BIGINT NOT NULL DEFAULT 0,
    partners_prev BIGINT NOT NULL DEFAULT 0,
    provinces INTEGER NOT NULL DEFAULT 0,
    provinces_total INTEGER NOT NULL DEFAULT 0,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (window_days, as_of, province_code)
);
-- 2026-12-11: KPI window theo tỉnh — province_code '' = hàng toàn quốc (DB cũ nhận cột + PK mới qua 2 câu dưới, chạy lại an toàn, khối DO 1 dòng để splitter không cắt nhầm).
ALTER TABLE acm_kpi_window ADD COLUMN IF NOT EXISTS province_code TEXT NOT NULL DEFAULT '';
DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'acm_kpi_window_pkey' AND pg_get_constraintdef(oid) LIKE '%province_code%') THEN ALTER TABLE acm_kpi_window DROP CONSTRAINT acm_kpi_window_pkey; ALTER TABLE acm_kpi_window ADD PRIMARY KEY (window_days, as_of, province_code); END IF; END $$;

CREATE TABLE IF NOT EXISTS acm_top_partners_window (
    window_days INTEGER NOT NULL,
    as_of DATE NOT NULL,
    province_code TEXT NOT NULL DEFAULT '',
    workspace_id BIGINT NOT NULL,
    rank BIGINT NOT NULL,
    workspace_name TEXT,
    workspace_class TEXT,
    business_category TEXT,
    views BIGINT NOT NULL DEFAULT 0,
    places BIGINT NOT NULL DEFAULT 0,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (window_days, as_of, province_code, workspace_id)
);
-- 2026-12-09: partners theo tỉnh — province_code '' = hàng toàn quốc
-- (sync toàn quốc không truyền tỉnh, theo quy ước '' = NULL phía
-- function như business_category/mien). DB đã tồn tại (bảng tạo trước
-- khi có cột này) nhận cột + PK mới qua 2 câu dưới đây trong cùng 1 lần
-- apply (ADD COLUMN IF NOT EXISTS nên chạy lại an toàn; khối DO chỉ
-- đổi PK khi PK cũ chưa có province_code — viết 1 dòng để splitter
-- tách câu `;` + newline của test/conftest không cắt nhầm bên trong).
ALTER TABLE acm_top_partners_window ADD COLUMN IF NOT EXISTS province_code TEXT NOT NULL DEFAULT '';
DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'acm_top_partners_window_pkey' AND pg_get_constraintdef(oid) LIKE '%province_code%') THEN ALTER TABLE acm_top_partners_window DROP CONSTRAINT acm_top_partners_window_pkey; ALTER TABLE acm_top_partners_window ADD PRIMARY KEY (window_days, as_of, province_code, workspace_id); END IF; END $$;

CREATE TABLE IF NOT EXISTS acm_sync_runs (
    id SERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    functions_called INTEGER NOT NULL DEFAULT 0,
    rows_written INTEGER NOT NULL DEFAULT 0,
    error TEXT
);

-- === Culture Points (Wikidata, CC0) — điểm văn hóa công khai ===
-- Nguồn ngoài (query.wikidata.org/sparql, không key) -> bảng này ->
-- GET /v1/culture-points chỉ đọc (xem docs/culture-points-wikidata.md).
-- Tọa độ TRẢ THẲNG cho client: di tích/bảo tàng là địa điểm công khai,
-- khác quy tắc hexes (dữ liệu địa điểm kinh doanh, không trả tọa độ thô).
-- PK (qid, type): 1 QID có thể thuộc 2 nhóm (vd Q10743440 Bến Nhà Rồng
-- vừa museum vừa heritage) nên qid đơn không đủ làm PK.
-- province = tên tỉnh app (scripts/data/provinces.csv, 34 tỉnh sau sắp
-- xếp 2025); province_code = mã ACM (resolve lúc sync, NULL khi ACM
-- chưa sync — endpoint lọc fallback theo tên tỉnh). province NULL =
-- Wikidata không có P131 hoặc P131 không map được (KHÔNG gán nhầm tỉnh);
-- các dòng này vẫn hiển thị toàn quốc.
-- retrieved_at: thời điểm lấy từ Wikidata (chung 1 lần sync); asOf của
-- endpoint = MAX(retrieved_at).
CREATE TABLE IF NOT EXISTS culture_points (
    qid TEXT NOT NULL,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    province TEXT,
    province_code TEXT,
    lat DOUBLE PRECISION NOT NULL,
    lng DOUBLE PRECISION NOT NULL,
    admin_unit TEXT,
    description TEXT,
    source_url TEXT NOT NULL,
    license TEXT NOT NULL DEFAULT 'CC0',
    attribution TEXT NOT NULL DEFAULT 'Wikidata, CC0',
    -- Ưu tiên hiển thị (2026-12-12): sitelinks = wikibase:sitelinks
    -- (số bài Wikipedia, proxy độ nổi tiếng), unesco = có P757.
    -- Endpoint suy priority_tier large/medium/small từ 2 cột này +
    -- ngưỡng config (CULTURE_PRIORITY_SITELINKS_*), không lưu tier.
    sitelinks INTEGER NOT NULL DEFAULT 0,
    unesco BOOLEAN NOT NULL DEFAULT FALSE,
    retrieved_at TIMESTAMPTZ NOT NULL,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (qid, type)
);
CREATE INDEX IF NOT EXISTS idx_culture_points_type ON culture_points (type);
CREATE INDEX IF NOT EXISTS idx_culture_points_province_code ON culture_points (province_code);
CREATE INDEX IF NOT EXISTS idx_culture_points_province ON culture_points (province);
-- DB cũ (bảng tạo trước 2026-12-12) nhận 2 cột ưu tiên qua ALTER
-- trong cùng 1 lần apply (IF NOT EXISTS nên chạy lại an toàn; dòng cũ
-- mặc định 0/false cho tới lần culture sync kế tiếp ghi đè).
ALTER TABLE culture_points ADD COLUMN IF NOT EXISTS sitelinks INTEGER NOT NULL DEFAULT 0;
ALTER TABLE culture_points ADD COLUMN IF NOT EXISTS unesco BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS culture_sync_runs (
    id SERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    groups_fetched INTEGER NOT NULL DEFAULT 0,
    rows_written INTEGER NOT NULL DEFAULT 0,
    unmapped_province INTEGER NOT NULL DEFAULT 0,
    detail TEXT,
    error TEXT
);

-- === Transport Points (OpenStreetMap, ODbL) — layer giao thông ===
-- Nguồn ngoài (Overpass API, 1 query/tuần, không key) -> bảng này ->
-- GET /v1/transport-points chỉ đọc (xem docs/transport-points-osm.md).
-- Bảng RIÊNG chỉ chứa dữ liệu OSM: licence ODbL share-alike cho
-- derivative database chỉ gọn trong bảng này, không lan sang ACM/
-- văn hóa. Attribution bắt buộc: '© OpenStreetMap contributors'.
-- source_id = 'osm:node/<id>' | 'osm:way/<id>' | 'osm:relation/<id>';
-- PK (source_id, type) như culture (1 element 1 type sau phân loại,
-- PK kép giữ đối xứng + an toàn nếu phân loại đổi).
-- type/priority (DATA ở app/services/transport_sync.py, 1 nơi):
-- airport=5, port=4, railway_station=3, metro_station=2, bus_rest=1
-- (bến xe + trạm dừng nghỉ gộp 1 loại theo chốt với FE).
-- province = tên tỉnh app (point-in-polygon với ranh giới tỉnh seed
-- scripts/data/vietnam-provinces.json, 63 polygon tỉnh cũ đã map 34
-- tỉnh 2025); NULL khi điểm không khớp polygon nào (vẫn hiện toàn
-- quốc). province_code = mã ACM resolve lúc sync, NULL khi ACM chưa
-- sync (endpoint lọc fallback theo tên tỉnh).
-- retrieved_at: thời điểm lấy từ Overpass; asOf endpoint = MAX.
CREATE TABLE IF NOT EXISTS transport_points (
    source_id TEXT NOT NULL,
    type TEXT NOT NULL,
    name TEXT NOT NULL,
    province TEXT,
    province_code TEXT,
    priority INTEGER NOT NULL,
    lat DOUBLE PRECISION NOT NULL,
    lng DOUBLE PRECISION NOT NULL,
    source_url TEXT NOT NULL,
    license TEXT NOT NULL DEFAULT 'ODbL',
    attribution TEXT NOT NULL DEFAULT '© OpenStreetMap contributors',
    retrieved_at TIMESTAMPTZ NOT NULL,
    synced_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (source_id, type)
);
CREATE INDEX IF NOT EXISTS idx_transport_points_type ON transport_points (type);
CREATE INDEX IF NOT EXISTS idx_transport_points_province_code ON transport_points (province_code);
CREATE INDEX IF NOT EXISTS idx_transport_points_province ON transport_points (province);
CREATE INDEX IF NOT EXISTS idx_transport_points_priority ON transport_points (priority);

CREATE TABLE IF NOT EXISTS transport_sync_runs (
    id SERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    groups_fetched INTEGER NOT NULL DEFAULT 0,
    rows_written INTEGER NOT NULL DEFAULT 0,
    unmapped_province INTEGER NOT NULL DEFAULT 0,
    detail TEXT,
    error TEXT
);

-- MCP API keys (2026-12-04): khóa JWT riêng cho MCP server /mcp.
-- Chỉ lưu key_id (jti trong JWT), KHÔNG lưu plaintext key; key trả 1 lần
-- lúc generate. Thu hồi = set revoked_at (soft, giữ audit).
CREATE TABLE IF NOT EXISTS mcp_api_keys (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'root')),
    key_id TEXT NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
-- BLOCK-3 (2026-12-04): hạn sống khóa — DB đã tồn tại (bảng tạo trước
-- khi có cột này) nhận cột qua ALTER dưới đây trong cùng 1 lần apply
-- `psql -f db/awing_schema.sql` (IF NOT EXISTS nên chạy lại an toàn).
ALTER TABLE mcp_api_keys ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;

-- === View panel /v1 (2026-12-12) — database tự aggregation ===
-- Tran duyệt: bảng dữ liệu API v1 có view tương ứng để giảm code,
-- database tự làm phần cộng dồn/lọc phạm vi, BE chỉ SELECT + WHERE
-- và enforce tier từ token (view không chứa logic tier). Đợt này 3
-- panel: snapshot, xếp hạng tỉnh (B4), theo miền (B1). Nguồn số liệu
-- và ngữ nghĩa giữ nguyên như code cũ, view chỉ đóng gói aggregation.
-- CREATE OR REPLACE nên boot áp lại idempotent trên DB cũ. Lưu ý:
-- đổi danh sách cột của view sau này phải DROP VIEW trước vì
-- CREATE OR REPLACE không bỏ/đổi tên cột được.

-- v_kpi_window: KPI cửa sổ theo phạm vi cho snapshot. scope_type
-- national (scope_key '') và province (scope_key = mã tỉnh) là hàng
-- acm_kpi_window nguyên trạng, region (scope_key Bac/Trung/Nam) cộng
-- hàng tỉnh thuộc miền. Thành viên miền suy đúng như code resolve
-- filter region: province_code có region_name thuộc region_mappings
-- của miền đó, lấy DISTINCT cặp (tỉnh, miền) để tỉnh không bị cộng
-- 2 lần nếu region_name đổi theo thời gian. n_provinces = số hàng
-- tỉnh đã cộng vào hàng region, code so với số tỉnh kỳ vọng để phát
-- hiện sync thiếu hàng rồi fallback daily như cũ. partners của hàng
-- region để NULL có chủ đích: partners distinct không cộng theo tỉnh
-- được, snapshot vẫn lấy từ top-partners window.
CREATE OR REPLACE VIEW v_kpi_window AS
SELECT 'national' AS scope_type, '' AS scope_key, window_days, as_of,
       views, views_prev, views_change_pct, avg_views_per_day,
       views_per_minute, places, places_prev, partners, partners_prev,
       provinces, provinces_total, 1 AS n_provinces
  FROM acm_kpi_window
 WHERE province_code = ''
UNION ALL
SELECT 'province', province_code, window_days, as_of,
       views, views_prev, views_change_pct, avg_views_per_day,
       views_per_minute, places, places_prev, partners, partners_prev,
       provinces, provinces_total, 1
  FROM acm_kpi_window
 WHERE province_code <> ''
UNION ALL
SELECT 'region', m.region, k.window_days, k.as_of,
       SUM(k.views), SUM(k.views_prev), NULL, NULL, NULL,
       SUM(k.places), SUM(k.places_prev), NULL, NULL, NULL, NULL,
       COUNT(*)
  FROM acm_kpi_window k
  JOIN (SELECT DISTINCT pd.province_code, rm.region
          FROM acm_province_daily pd
          JOIN region_mappings rm ON rm.region_name = pd.region_name) m
    ON m.province_code = k.province_code
 WHERE k.province_code <> ''
 GROUP BY m.region, k.window_days, k.as_of;

-- v_province_ranking: hàng tỉnh theo ngày đã chuẩn hoá cho B4 (mien
-- rỗng thành NULL như API trả). Cửa sổ [from, to] là tham số request
-- nên aggregation theo cửa sổ nằm trong câu SELECT của repo trên
-- view này thay vì vòng lặp Python như cũ. Nguồn vẫn daily.
CREATE OR REPLACE VIEW v_province_ranking AS
SELECT day, province_code, province_name, region_name,
       NULLIF(mien, '') AS mien, views, places, partners, top_categories
  FROM acm_province_daily;

-- v_reach_by_region: hàng miền theo ngày đã chuẩn hoá cho B1 (mien
-- rỗng thành NULL). Cùng lý do cửa sổ như v_province_ranking, repo
-- cộng views trong cửa sổ và places/provinces ở ngày cuối bằng một
-- câu SELECT trên view này. Nguồn vẫn acm_mien_daily.
CREATE OR REPLACE VIEW v_reach_by_region AS
SELECT day, NULLIF(mien, '') AS mien, views, places, provinces
  FROM acm_mien_daily;

ALTER TABLE leads ADD COLUMN IF NOT EXISTS industries TEXT;
