"""Cấu hình backend từ biến môi trường (xem backend/.env.example)."""

import logging
import os
from pathlib import Path

from dotenv import load_dotenv

# Tự nạp BE_inventory/.env khi chạy local (không cần --env-file). Biến đã có
# trong môi trường (Docker, shell export) được ưu tiên, không bị ghi đè.
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)

logger = logging.getLogger("awing.backend.config")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
DB_SCHEMA = os.environ.get("DB_SCHEMA", "awing")
# Bump sau deploy đổi shape JSON / pipeline — prefix cache key (invalidate không SCAN).
DATA_CACHE_VERSION = os.environ.get("DATA_CACHE_VERSION", "1")
# Chỉ export/upload volume local; không còn SQLite.
DATABASE_PATH = os.environ.get("DATABASE_PATH", "")
PORT = int(os.environ.get("PORT", "8000"))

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
JWT_EXPIRE_HOURS = 24

STRAPI_WEBHOOK_SECRET = os.environ.get("STRAPI_WEBHOOK_SECRET", "")

# BE 8 — cầu revalidate sang Next.js: FastAPI gọi POST /api/revalidate của
# Frontend với secret chung để xóa tag `strapi:<collection>` khi Strapi
# publish/unpublish/update. Để trống REVALIDATE_SECRET thì bỏ qua bước này
# (chỉ còn SSE content-updated); FRONTEND_URL là origin của Next.js.
FRONTEND_URL = os.environ.get("FRONTEND_URL", "http://localhost:3000").rstrip("/")
REVALIDATE_SECRET = os.environ.get("REVALIDATE_SECRET", "")

# Chu kỳ vòng tăng trưởng số liệu mẫu (giây) — app/realtime.py.
REALTIME_INTERVAL_SECONDS = 30

# Tăng trưởng số liệu mẫu (tran 18/11/2026): mỗi chu kỳ realtime, backend cộng
# dồn số liệu vào SQLite rồi đẩy snapshot mới — số trên giao diện tăng dần.
# Đây là số tăng tổng hợp cho dữ liệu mẫu; khi có nguồn số liệu thật thì tắt
# (GROWTH_ENABLED=false) và thay bằng ingestion thật.
GROWTH_ENABLED = os.environ.get("GROWTH_ENABLED", "false").lower() in (
    "1",
    "true",
    "yes",
)
# Số lượt kết nối cộng thêm mỗi chu kỳ (mặc định +13/30s). Các số
# khác (reach, engagements, impressions/ngày, monthly) tăng theo cùng tỉ lệ %
# so với tổng hiện tại của chúng (xem app/growth.py). (.env.example đặt
# 100000 để demo nhảy số rõ — giá trị đó chỉ có khi đặt env.)
GROWTH_CONNECTIONS_PER_CYCLE = int(
    os.environ.get("GROWTH_CONNECTIONS_PER_CYCLE", "13")
)

# Lead + OTP (BE 11-13, R1-2).
# Turnstile: secret key của Cloudflare. Để trống = chế độ giả lập (quyết
# định #4 chưa chốt): backend chấp nhận mọi token (kể cả null) và ghi log,
# KHÔNG gọi siteverify. Khi có secret thì token sai bị từ chối thật.
TURNSTILE_SECRET = os.environ.get("TURNSTILE_SECRET", "")
# Email: "fake" (mặc định — chưa chốt nhà cung cấp SES/SendGrid, quyết định
# #4): chỉ ghi log nội dung email, không gửi thật. "ses"/"sendgrid" chưa
# được cài đặt — đặt tên khác fake thì gửi email trả lỗi rõ ràng.
EMAIL_PROVIDER = os.environ.get("EMAIL_PROVIDER", "fake").lower()
EMAIL_FROM = os.environ.get("EMAIL_FROM", "no-reply@awing.vn")
OTP_TTL_MINUTES = int(os.environ.get("OTP_TTL_MINUTES", "10"))
OTP_MAX_ATTEMPTS = int(os.environ.get("OTP_MAX_ATTEMPTS", "5"))
OTP_RESEND_COOLDOWN_SECONDS = int(
    os.environ.get("OTP_RESEND_COOLDOWN_SECONDS", "60")
)
# Token lead cấp sau khi xác thực OTP (dùng cho PATCH /api/leads/{id}).
LEAD_TOKEN_EXPIRE_MINUTES = int(os.environ.get("LEAD_TOKEN_EXPIRE_MINUTES", "60"))
# Rate limit tạo lead: số request / phút / email (chống spam form).
# Sau kiến trúc BFF mọi request đều qua proxy Next.js nên giới hạn theo IP
# thành giới hạn chung toàn site — giới hạn theo email trong payload.
LEAD_RATE_LIMIT_PER_MINUTE = int(os.environ.get("LEAD_RATE_LIMIT_PER_MINUTE", "5"))
# Rate limit các POST công khai còn lại (theo email).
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
# Thời gian cache chỉ mục tìm kiếm trong bộ nhớ (giây).
SEARCH_CACHE_TTL_SECONDS = int(os.environ.get("SEARCH_CACHE_TTL_SECONDS", "300"))
UPLOADS_DIR = os.environ.get("UPLOADS_DIR", "./uploads")
# Double opt-in newsletter (BE 17): link xác nhận hết hạn sau số ngày này.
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
# đăng nhập 5/phút/email+IP, PATCH /v1/me 5/phút/user.
REGISTER_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("REGISTER_RATE_LIMIT_PER_MINUTE", "5")
)
LOGIN_RATE_LIMIT_PER_MINUTE = int(os.environ.get("LOGIN_RATE_LIMIT_PER_MINUTE", "5"))
ME_PATCH_RATE_LIMIT_PER_MINUTE = int(
    os.environ.get("ME_PATCH_RATE_LIMIT_PER_MINUTE", "5")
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
# TTL cache profile user Keycloak (giây) + discovery document OIDC (giây).
KC_USER_CACHE_TTL_SECONDS = int(os.environ.get("KC_USER_CACHE_TTL_SECONDS", "120"))
KC_DISCOVERY_CACHE_TTL_SECONDS = int(
    os.environ.get("KC_DISCOVERY_CACHE_TTL_SECONDS", "3600")
)

# R2-1 — Data API + ETL mô phỏng (BE 27-38, Docs §6/§8.3).
# ETL chạy 1 lần/ngày, xong trước 07:00 (DATA-01): scheduler kiểm tra mỗi
# phút, chạy khi tới ETL_RUN_HOUR; tới ETL_ALERT_HOUR mà chưa có lần chạy
# thành công trong ngày thì ghi cảnh báo [DATA_API_ALERT].
ETL_RUN_HOUR = int(os.environ.get("ETL_RUN_HOUR", "6"))
ETL_ALERT_HOUR = int(os.environ.get("ETL_ALERT_HOUR", "7"))
# Số ngày lịch sử ETL giữ trong fact_daily_metrics (365 để thẻ "Mỗi tháng"
# 12 tháng chạy được cho tầng cho phép; hex chỉ giữ ETL_HEX_HISTORY_DAYS).
ETL_HISTORY_DAYS = int(os.environ.get("ETL_HISTORY_DAYS", "365"))
ETL_HEX_HISTORY_DAYS = int(os.environ.get("ETL_HEX_HISTORY_DAYS", "90"))
# Cache trong tiến trình (BE chưa có Redis — Redis là điểm thay sau, xem
# app/data_api/cache.py): Khách 24h, Lead/Tài khoản 1h; xóa sau mỗi lần ETL.
DATA_API_GUEST_CACHE_TTL_SECONDS = int(
    os.environ.get("DATA_API_GUEST_CACHE_TTL_SECONDS", "86400")
)
DATA_API_LEAD_CACHE_TTL_SECONDS = int(
    os.environ.get("DATA_API_LEAD_CACHE_TTL_SECONDS", "3600")
)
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
