"""Cấu hình backend từ biến môi trường (xem backend/.env.example)."""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

# Tự nạp BE_inventory/.env khi chạy local (không cần --env-file). Biến đã có
# trong môi trường (Docker, shell export) được ưu tiên, không bị ghi đè.
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env", override=False)

logger = logging.getLogger("awing.backend.config")


def _int_env(name: str, default: int) -> int:
    """Đọc biến env dạng int; giá trị rác -> default (giữ hành vi cũ tại"""
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


DATABASE_URL = os.environ.get("DATABASE_URL", "")
# Phase 2A: driver async — cả 2 URL dùng scheme ``postgresql+asyncpg://``
# (xem .env.example + k8s/secret.yaml). URL cũ còn ``+psycopg`` được
# pg_conn._normalize_url đổi sang +asyncpg kèm cảnh báo, để Secret thật
# chưa đổi vẫn chạy cho tới khi tran đổi scheme.
# ACMBASE_URL — Postgres EXTERNAL ngoài cụm, CHỈ phục vụ API v1
# (facts/aggregates). DECIDED (tran 2026-12-03 23:25):
# (a) chưa set -> fallback đọc từ DATABASE_URL (biến tùy chọn, KHÔNG
# fail-closed — giữ hành vi hiện tại cho deploy cũ/dev);
# (b) ACM là READ-ONLY — đường ghi của /v1 (data_access_log, bản ghi
# export) ở lại DATABASE_URL; mất kết nối ACM thì dùng dữ liệu cũ trong
# cache (stale-serving, không 503 nếu cache còn dữ liệu — việc của cache
# layer Phase 1.5/2, không phải wave này).
# (c) Gộp DB: ACMBASE_URL = DATABASE_URL -> cùng DB, schema awing +
# reporting tách bạch; sync probe function reporting.* trước khi chạy.
ACMBASE_URL = os.environ.get("ACMBASE_URL", "")
DB_SCHEMA = os.environ.get("DB_SCHEMA", "awing")
# Tự áp db/awing_schema.sql lúc boot (app/migrate.py). Mặc định bật; đặt
# false khi DDL do nền tảng áp tay / role BE không phải owner bảng.
DB_AUTO_MIGRATE = os.environ.get("DB_AUTO_MIGRATE", "true").strip().lower() not in (
    "0", "false", "no", "off",
)
# Bump sau deploy đổi shape JSON / pipeline — prefix cache key (invalidate không SCAN).
# Phase 1.5: /v1 đổi nguồn đọc sang bảng acm_* (đồng bộ từ ACM) -> bump 1 -> 2.
# Phần B (2026-12-04): breakdown by=region đổi nguồn sang acm_mien_daily -> bump 2 -> 3.
# Bảng chuẩn tran 2026-12-04 15:32: snapshot thêm places_prev/partners_prev/
# provinces_total + provinces/top đổi sang cửa sổ -> bump 3 -> 4.
# partners/top thêm total/total_in_category -> bump 6 -> 7.
DATA_CACHE_VERSION = os.environ.get("DATA_CACHE_VERSION", "7")
PORT = int(os.environ.get("PORT", "8000"))

# Biến env trước đây đọc lẻ ngoài config (wave 1A gom về đây, plan §2 D-7):
# APP_ENV (routers/webhooks.py), TRUSTED_PROXY_HOPS (rate_limit.py),
# DATA_STALE_DAYS (repositories/facts_repo.py). Chỗ đọc cũ đổi sang config.*.
APP_ENV = os.environ.get("APP_ENV", "")
TRUSTED_PROXY_HOPS = max(0, _int_env("TRUSTED_PROXY_HOPS", 0))
DATA_STALE_DAYS = max(0, _int_env("DATA_STALE_DAYS", 2))

FRONTEND_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("FRONTEND_ORIGIN", "http://localhost:3000").split(",")
    if origin.strip()
]

# BE 40c: luồng Google của BE đã XOÁ (xem docs/r2-3-auth.md §BE 40c).
# Đăng nhập Google (nếu cần) đi qua Keycloak IdP brokering — FE repo làm
# song song; BE không giữ GOOGLE_CLIENT_ID/SECRET nữa.

# Secret ký JWT. Không có env thì FAIL NGAY lúc khởi động (không dùng secret
# mặc định mà ai cũng đọc được trong repo). Giá trị mặc định trong
# .env.example chỉ để chạy thử local — dùng nó thì backend vẫn chạy nhưng
# ghi cảnh báo lớn ở log.
_DEFAULT_JWT_SECRET = "doi-secret-nay-khi-chay-that"
JWT_SECRET = os.environ.get("JWT_SECRET", "")
if not JWT_SECRET:
    raise RuntimeError(
        "JWT_SECRET chưa cấu hình — đặt giá trị ngẫu nhiên trong .env (xem .env.example)."
    )
if JWT_SECRET == _DEFAULT_JWT_SECRET:
    logger.warning(
        "JWT_SECRET đang dùng giá trị mặc định trong .env.example — "
        "đổi thành giá trị ngẫu nhiên trước khi chạy thật."
    )
STRAPI_WEBHOOK_SECRET = os.environ.get("STRAPI_WEBHOOK_SECRET", "")

# BE 8 — cầu revalidate sang Next.js: FastAPI gọi POST /api/revalidate của
# Frontend với secret chung để xóa tag `strapi:<collection>` khi Strapi
# publish/unpublish/update. Để trống REVALIDATE_SECRET thì bỏ qua bước này
# (chỉ còn SSE content-updated); FRONTEND_URL là origin của Next.js.
FRONTEND_URL = os.environ.get("FRONTEND_URL", "http://localhost:3000").rstrip("/")
REVALIDATE_SECRET = os.environ.get("REVALIDATE_SECRET", "")

# Lead + OTP (BE 11-13, R1-2).
# Chống spam lead: rate limit email+IP + honeypot (không Turnstile,
# tran 2026-12-17).
# Email: "fake" (mặc định): chỉ ghi log nội dung email, không gửi thật.
# "smtp" (Lark Mail — quyết định #4 chốt 2026-12-10, thay SES/SendGrid):
# gửi thật qua SMTP_SSL smtp.larksuite.com:465, login bằng SMTP_USER +
# SMTP_PASSWORD (mã ủy quyền Lark Mail, lấy từ ENV, không hardcode).
# "ses"/"sendgrid" chưa được cài đặt — đặt tên khác fake/smtp thì gửi
# email trả lỗi rõ ràng.
EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "fake").lower()
EMAIL_FROM = os.environ.get("EMAIL_FROM", "no-reply@awing.vn")
# SMTP (Lark Mail, cấu hình tran cấp 2026-12-10): SMTP_USER là địa chỉ
# email gửi, SMTP_PASSWORD là mã ủy quyền Lark Mail (không phải mật khẩu
# đăng nhập Lark). Để trống cả hai = provider smtp không gửi được.
SMTP_HOST = os.environ.get("SMTP_HOST", "smtp.larksuite.com")
SMTP_PORT = _int_env("SMTP_PORT", 465)
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_USE_SSL = os.environ.get("SMTP_USE_SSL", "true").strip().lower() not in (
    "0", "false", "no", "off",
)
# CRM webhook Lark Base automation (tran 2026-12-17): URL dạng
# https://<tenant>.jp.larksuite.com/base/automation/webhook/event/<token>
# CRM_WEBHOOK_URL = URL webhook đầy đủ (không nối token vào cuối path).
# CRM_WEBHOOK_TOKEN (nếu có) được gửi qua header Authorization: Bearer.
# URL trống = bỏ qua, chỉ ghi log fake.
# Token là secret: chỉ qua env/Secret, không hardcode, không log URL.
CRM_WEBHOOK_URL = os.environ.get("CRM_WEBHOOK_URL", "").strip()
CRM_WEBHOOK_TOKEN = os.environ.get("CRM_WEBHOOK_TOKEN", "").strip()
OTP_TTL_MINUTES = int(os.environ.get("OTP_TTL_MINUTES", "10"))
OTP_MAX_ATTEMPTS = int(os.environ.get("OTP_MAX_ATTEMPTS", "5"))
OTP_RESEND_COOLDOWN_SECONDS = int(
    os.environ.get("OTP_RESEND_COOLDOWN_SECONDS", "60")
)
LEAD_TOKEN_EXPIRE_MINUTES = int(os.environ.get("LEAD_TOKEN_EXPIRE_MINUTES", "60"))
# Rate limit tạo lead: số request / phút / email (chống spam form).
# Sau kiến trúc BFF mọi request đều qua proxy Next.js nên giới hạn theo IP
# thành giới hạn chung toàn site — giới hạn theo email trong payload.
LEAD_RATE_LIMIT_PER_MINUTE = int(os.environ.get("LEAD_RATE_LIMIT_PER_MINUTE", "5"))
# Giới hạn tạo lead theo IP (chống đổi email né giới hạn theo email).
LEAD_IP_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("LEAD_IP_RATE_LIMIT_PER_MINUTE", "20")
)
CONTACT_RATE_LIMIT_PER_MINUTE = int(os.environ.get("CONTACT_RATE_LIMIT_PER_MINUTE", "5"))
NEWSLETTER_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("NEWSLETTER_RATE_LIMIT_PER_MINUTE", "5")
)
EVENT_REGISTER_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("EVENT_REGISTER_RATE_LIMIT_PER_MINUTE", "5")
)
CV_APPLY_RATE_LIMIT_PER_MINUTE = int(os.environ.get("CV_APPLY_RATE_LIMIT_PER_MINUTE", "3"))

# BE 18-20 — tìm kiếm trên FastAPI (không Meilisearch, theo kiến trúc đã
# chốt 23/11): URL Strapi để đọc nội dung công khai làm chỉ mục tìm kiếm.
# Để trống thì /api/search chỉ dùng chỉ mục dự phòng (6 sản phẩm +
# 26 solution, dữ liệu tĩnh trong code).
STRAPI_URL = os.environ.get("STRAPI_URL", "").rstrip("/")
SEARCH_CACHE_TTL_SECONDS = int(os.environ.get("SEARCH_CACHE_TTL_SECONDS", "300"))
UPLOADS_DIR = os.environ.get("UPLOADS_DIR", "./uploads")
NEWSLETTER_CONFIRM_TTL_DAYS = int(
    os.environ.get("NEWSLETTER_CONFIRM_TTL_DAYS", "7")
)

# R2-3 — Tài khoản + đăng nhập (BE 39-42, D-R2-04: Keycloak tự host).
# Keycloak chạy trong Compose ở repo FE (docker-compose.yml: keycloak +
# keycloak-db, realm `awing`, client `awing-web`). BE chạy trên host nên
# KEYCLOAK_URL là địa chỉ Keycloak publish ra host (mặc định 8080).
# Client secret KHÔNG nằm trong repo: lấy trong Admin Console (Clients →
# awing-web → Credentials) sau khi import realm. Để trống cả 4 biến thì
# GET /api/auth/keycloak trả 503 AUTH_NOT_CONFIGURED (như Google).
KEYCLOAK_URL = os.environ.get("KEYCLOAK_URL", "").rstrip("/")
KEYCLOAK_REALM = os.environ.get("KEYCLOAK_REALM", "awing")
KEYCLOAK_CLIENT_ID = os.environ.get("KEYCLOAK_CLIENT_ID", "")
KEYCLOAK_CLIENT_SECRET = os.environ.get("KEYCLOAK_CLIENT_SECRET", "")
# BE 40c — Keycloak Admin API (BE gọi sang Keycloak để quản lý tài khoản,
# vì BE không lưu user nữa). Client dịch vụ `awing-be` (confidential,
# service account enabled) trong cùng realm; secret lấy trong Admin
# Console (Clients → awing-be → Credentials) sau khi import realm.
# KEYCLOAK_ADMIN_URL mặc định = KEYCLOAK_URL (cùng host); đặt riêng khi
# Admin API đi qua địa chỉ nội bộ khác với URL public.
KEYCLOAK_SERVICE_CLIENT_ID = os.environ.get("KEYCLOAK_SERVICE_CLIENT_ID", "awing-be")
KEYCLOAK_SERVICE_CLIENT_SECRET = os.environ.get("KEYCLOAK_SERVICE_CLIENT_SECRET", "")
KEYCLOAK_ADMIN_URL = os.environ.get("KEYCLOAK_ADMIN_URL", "").rstrip("/")
# Rate limit đăng ký/tài khoản (kiến trúc Lead↔User §8): đăng ký 5/phút/IP,
# đăng nhập 5/phút/email+IP, PATCH /v1/me 5/phút/user, GET /v1/me* 5/phút/user.
REGISTER_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("REGISTER_RATE_LIMIT_PER_MINUTE", "5")
)
LOGIN_RATE_LIMIT_PER_MINUTE = int(os.environ.get("LOGIN_RATE_LIMIT_PER_MINUTE", "5"))
ME_PATCH_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("ME_PATCH_RATE_LIMIT_PER_MINUTE", "5")
)
ME_GET_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("ME_GET_RATE_LIMIT_PER_MINUTE", "5")
)
# BE 40c fix (M5): chỉ tin X-Forwarded-For khi peer trực tiếp (IP mà
# BE thấy trên socket) nằm trong các dải này — mặc định phủ localhost +
# mạng Docker (10/8, 172.16/12, 192.168/16). Peer ngoài dải → bỏ qua XFF,
# dùng IP peer trực tiếp (chống spoof IP để né rate limit). Production:
# BE chỉ được phép truy cập qua proxy Next.js (BFF) nên peer luôn là
# proxy tin cậy; đặt TRUSTED_PROXY_CIDRS theo đúng dải mạng proxy thật.
TRUSTED_PROXY_CIDRS = os.environ.get(
    "TRUSTED_PROXY_CIDRS",
    "127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
)
# Pipeline tạo tài khoản tự động (BE 40b): link kích hoạt trong email hết
# hạn sau số ngày này (token chỉ lưu dạng hash, dùng 1 lần).
ACTIVATION_LINK_TTL_DAYS = int(os.environ.get("ACTIVATION_LINK_TTL_DAYS", "7"))

# MCP server /mcp (2026-12-04) — service-key TẠM cho admin generate/delete
# khóa (plan §6 BLOCK-1, chờ tran chốt cơ chế admin lâu dài: role admin
# trong Keycloak hoặc giữ service-key). Để trống = admin API trả 503
# (fail-closed, không chấp nhận mọi request).
MCP_ADMIN_KEY = os.environ.get("MCP_ADMIN_KEY", "")
# Rate limit tạo khóa MCP: 10/phút (chống spam generate).
MCP_ADMIN_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("MCP_ADMIN_RATE_LIMIT_PER_MINUTE", "10")
)
# Rate limit /mcp (BLOCK-5, tran duyệt 2026-12-04): 60 request/phút/key
# (bằng /v1), đếm theo key_id — xem app/mcp_server/__init__.py.
MCP_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("MCP_RATE_LIMIT_PER_MINUTE", "60")
)
# Redis mới `redis-be` (BE + Keycloak cache, rate limit, Data API cache —
# 01/12/2026; xem docs/r2-3-auth.md §Redis). Service riêng trong
# docker-compose.yml (repo FE), KHÁC Redis `redis` của FE (Next Data
# Cache, allkeys-lru): redis-be chạy `noeviction` vì giữ dữ liệu
# session/thu hồi, không được xoá.
# REDIS_URL mặc định RỖNG = Redis TẮT (khớp docs/.env.example). redis-be
# trên host: redis://localhost:6380/0 (compose map 6380:6379); trong mạng
# Compose dùng redis://redis-be:6379/0. Có password thì nhúng
# vào URL: redis://:<mat-khau>@localhost:6380/0.
# Đặt REDIS_URL="" để TẮT Redis — BE chạy như cũ bằng cache/bộ nhớ trong
# tiến trình (fail-open, không 503, không crash).
REDIS_URL = os.environ.get("REDIS_URL", "")
KC_USER_CACHE_TTL_SECONDS = int(os.environ.get("KC_USER_CACHE_TTL_SECONDS", "120"))
KC_DISCOVERY_CACHE_TTL_SECONDS = int(
    os.environ.get("KC_DISCOVERY_CACHE_TTL_SECONDS", "3600")
)

# R2-1 — Data API (BE 27-38, Docs §6/§8.3). ETL ở ngoài BE (pipeline/DWH);
# BE chỉ đọc fact/dim qua Postgres, không còn ETL scheduler trên BE.
# Cache Data API trên Redis (backend chính từ 01/12/2026, xem
# app/data_api/cache.py): Khách và Lead/Tài khoản đều 1h (3600s); invalidate bằng
# TTL, bump DATA_CACHE_VERSION, hoặc tự động: sau mỗi lần sync ACM có ghi
# dòng (worker định kỳ, lần chạy lúc khởi động, trigger qua API admin) BE gọi
# cache.clear() — xoá data:* trên Redis + dict, giữ data:stale:*.
DATA_API_GUEST_CACHE_TTL_SECONDS = int(
    os.environ.get("DATA_API_GUEST_CACHE_TTL_SECONDS", "3600")
)
DATA_API_LEAD_CACHE_TTL_SECONDS = int(
    os.environ.get("DATA_API_LEAD_CACHE_TTL_SECONDS", "3600")
)
# TTL kho stale-serving (Phase 1.5): bản cache cũ giữ lại tối đa 7 ngày
# để trả khi DB lỗi kết nối; hết 7 ngày thì stale cũng hết (→ 503).
DATA_API_STALE_CACHE_TTL_SECONDS = int(
    os.environ.get("DATA_API_STALE_CACHE_TTL_SECONDS", "604800")
)
# Đồng bộ ACM -> App DB (Phase 1.5, D-SYNC-01/02/04): AcmSyncWorker chạy
# mỗi khoảng này, mỗi lần sync N ngày gần nhất; KPI + top partners sync
# theo các khung cửa sổ liệt kê ở đây (quy ước tên khung: 7=D7, 30=D30,
# 90=D90, 365=D365 — giá trị env/API vẫn là số ngày).
ACM_SYNC_INTERVAL_SECONDS = int(os.environ.get("ACM_SYNC_INTERVAL_SECONDS", "21600"))
ACM_SYNC_DAYS = int(os.environ.get("ACM_SYNC_DAYS", "3"))
# Joint tỉnh x loại: ngày sync/run (34 call/ngày); backfill thì tăng env tạm thời.
ACM_SYNC_JOINT_DAYS = int(os.environ.get("ACM_SYNC_JOINT_DAYS", "3"))
ACM_SYNC_WINDOWS = tuple(
    int(x) for x in os.environ.get("ACM_SYNC_WINDOWS", "7,30,90,365").split(",") if x
)
# Đồng bộ Culture Points (2026-12-10, thiết kế lại không script):
# CultureSyncWorker chạy mỗi khoảng này; lần đầu trễ 600s sau boot (1 lần
# sync mất 5–10 phút chờ WDQS — để BE phục vụ API trước, tránh dội WDQS
# ngay lúc restart); tắt riêng bằng CULTURE_SYNC_ENABLED=false (vẫn
# trigger được tay qua API admin).
CULTURE_SYNC_INTERVAL_SECONDS = int(
    os.environ.get("CULTURE_SYNC_INTERVAL_SECONDS", "604800")
)
CULTURE_SYNC_FIRST_RUN_DELAY_SECONDS = int(
    os.environ.get("CULTURE_SYNC_FIRST_RUN_DELAY_SECONDS", "600")
)
CULTURE_SYNC_ENABLED = os.environ.get("CULTURE_SYNC_ENABLED", "true").strip().lower() not in (
    "0", "false", "no", "off",
)
# Ngưỡng ưu tiên hiển thị Culture Points (priority_tier, 2026-12-12):
# large khi UNESCO (P757) hoặc sitelinks >= ngưỡng cao, medium khi
# sitelinks >= ngưỡng vừa, còn lại small. Chốt theo phân bố thật
# WDQS 2026-12-12 (153 item trong khung VN, sitelinks trung vị 2,
# p75=5, p90=15, UNESCO 20): 20/5 cho large 24 (~16%), medium 31,
# small 98 — xem docs/culture-points-wikidata.md.
CULTURE_PRIORITY_SITELINKS_LARGE = int(
    os.environ.get("CULTURE_PRIORITY_SITELINKS_LARGE", "20")
)
CULTURE_PRIORITY_SITELINKS_MEDIUM = int(
    os.environ.get("CULTURE_PRIORITY_SITELINKS_MEDIUM", "5")
)
# Đồng bộ Transport Points (OpenStreetMap/Overpass, 2026-12-12):
# TransportSyncWorker chạy mỗi khoảng này (5 query Overpass nhỏ theo
# loại/tuần, fair-use); lần đầu trễ 900s sau boot (lệch pha culture
# 600s để 2 worker không dội nguồn ngoài cùng lúc lúc restart); tắt
# riêng bằng TRANSPORT_SYNC_ENABLED=false (vẫn trigger được tay qua
# API admin).
TRANSPORT_SYNC_INTERVAL_SECONDS = int(
    os.environ.get("TRANSPORT_SYNC_INTERVAL_SECONDS", "604800")
)
TRANSPORT_SYNC_FIRST_RUN_DELAY_SECONDS = int(
    os.environ.get("TRANSPORT_SYNC_FIRST_RUN_DELAY_SECONDS", "900")
)
TRANSPORT_SYNC_ENABLED = os.environ.get(
    "TRANSPORT_SYNC_ENABLED", "true"
).strip().lower() not in ("0", "false", "no", "off")
# Endpoint Overpass theo thứ tự ưu tiên, phân tách dấu phẩy
# (2026-12-14): máy chính overpass-api.de trả 502 cả 3 lần ở 2 lần
# trigger 12/12 + 14/12 nên thêm mirror dự phòng kumi.systems +
# nchc.org.tw — cùng dữ liệu OSM/ODbL, attribution không đổi. Mỗi
# query theo loại thử lần lượt danh sách này; env rỗng/toàn khoảng
# trắng thì về mặc định (không để sync chạy với 0 endpoint).
_TRANSPORT_OVERPASS_ENDPOINTS_DEFAULT = (
    "https://overpass-api.de/api/interpreter,"
    "https://overpass.kumi.systems/api/interpreter,"
    "https://overpass.nchc.org.tw/api/interpreter"
)
TRANSPORT_OVERPASS_ENDPOINTS = tuple(
    dict.fromkeys(
        endpoint.strip()
        for endpoint in os.environ.get(
            "TRANSPORT_OVERPASS_ENDPOINTS",
            _TRANSPORT_OVERPASS_ENDPOINTS_DEFAULT,
        ).split(",")
        if endpoint.strip()
    )
) or tuple(_TRANSPORT_OVERPASS_ENDPOINTS_DEFAULT.split(","))
# Rate limit /v1/*: 60 req/phút theo danh tính (khách theo IP, lead theo
# lead_id, tài khoản theo email) — theo mẫu rate_limit.py.
DATA_API_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("DATA_API_RATE_LIMIT_PER_MINUTE", "60")
)
# Xuất file (BE 37-38): thư mục chứa file đã tạo (thêm exports/ vào
# .gitignore), link tải hết hạn sau số ngày này, hạn mức theo ngày.
EXPORTS_DIR = os.environ.get("EXPORTS_DIR", "./exports")
EXPORT_LINK_TTL_DAYS = int(os.environ.get("EXPORT_LINK_TTL_DAYS", "7"))
EXPORT_DAILY_LIMIT_LEAD = int(os.environ.get("EXPORT_DAILY_LIMIT_LEAD", "3"))
EXPORT_DAILY_LIMIT_ACCOUNT = int(
    os.environ.get("EXPORT_DAILY_LIMIT_ACCOUNT", "5")
)

__all__ = [
    "ACMBASE_URL",
    "ACM_SYNC_DAYS",
    "ACM_SYNC_INTERVAL_SECONDS",
    "ACM_SYNC_JOINT_DAYS",
    "ACM_SYNC_WINDOWS",
    "ACTIVATION_LINK_TTL_DAYS",
    "APP_ENV",
    "CONTACT_RATE_LIMIT_PER_MINUTE",
    "CRM_WEBHOOK_TOKEN",
    "CRM_WEBHOOK_URL",
    "CULTURE_PRIORITY_SITELINKS_LARGE",
    "CULTURE_PRIORITY_SITELINKS_MEDIUM",
    "CULTURE_SYNC_ENABLED",
    "CULTURE_SYNC_FIRST_RUN_DELAY_SECONDS",
    "CULTURE_SYNC_INTERVAL_SECONDS",
    "CV_APPLY_RATE_LIMIT_PER_MINUTE",
    "DATABASE_URL",
    "DATA_API_GUEST_CACHE_TTL_SECONDS",
    "DATA_API_LEAD_CACHE_TTL_SECONDS",
    "DATA_API_RATE_LIMIT_PER_MINUTE",
    "DATA_API_STALE_CACHE_TTL_SECONDS",
    "DATA_CACHE_VERSION",
    "DATA_STALE_DAYS",
    "DB_SCHEMA",
    "EMAIL_FROM",
    "EMAIL_PROVIDER",
    "EVENT_REGISTER_RATE_LIMIT_PER_MINUTE",
    "EXPORTS_DIR",
    "EXPORT_DAILY_LIMIT_ACCOUNT",
    "EXPORT_DAILY_LIMIT_LEAD",
    "EXPORT_LINK_TTL_DAYS",
    "FRONTEND_ORIGINS",
    "FRONTEND_URL",
    "JWT_SECRET",
    "KC_DISCOVERY_CACHE_TTL_SECONDS",
    "KC_USER_CACHE_TTL_SECONDS",
    "KEYCLOAK_ADMIN_URL",
    "KEYCLOAK_CLIENT_ID",
    "KEYCLOAK_CLIENT_SECRET",
    "KEYCLOAK_REALM",
    "KEYCLOAK_SERVICE_CLIENT_ID",
    "KEYCLOAK_SERVICE_CLIENT_SECRET",
    "KEYCLOAK_URL",
    "LEAD_RATE_LIMIT_PER_MINUTE",
    "LEAD_TOKEN_EXPIRE_MINUTES",
    "LOGIN_RATE_LIMIT_PER_MINUTE",
    "MCP_ADMIN_KEY",
    "MCP_ADMIN_RATE_LIMIT_PER_MINUTE",
    "MCP_RATE_LIMIT_PER_MINUTE",
    "ME_GET_RATE_LIMIT_PER_MINUTE",
    "ME_PATCH_RATE_LIMIT_PER_MINUTE",
    "NEWSLETTER_CONFIRM_TTL_DAYS",
    "NEWSLETTER_RATE_LIMIT_PER_MINUTE",
    "OTP_MAX_ATTEMPTS",
    "OTP_RESEND_COOLDOWN_SECONDS",
    "OTP_TTL_MINUTES",
    "PORT",
    "REDIS_URL",
    "REGISTER_RATE_LIMIT_PER_MINUTE",
    "REVALIDATE_SECRET",
    "SEARCH_CACHE_TTL_SECONDS",
    "SMTP_HOST",
    "SMTP_PASSWORD",
    "SMTP_PORT",
    "SMTP_USE_SSL",
    "SMTP_USER",
    "STRAPI_URL",
    "STRAPI_WEBHOOK_SECRET",
    "TRANSPORT_OVERPASS_ENDPOINTS",
    "TRANSPORT_SYNC_ENABLED",
    "TRANSPORT_SYNC_FIRST_RUN_DELAY_SECONDS",
    "TRANSPORT_SYNC_INTERVAL_SECONDS",
    "TRUSTED_PROXY_CIDRS",
    "TRUSTED_PROXY_HOPS",
    "UPLOADS_DIR",
]
