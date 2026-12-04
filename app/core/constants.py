"""Magic numbers/strings tập trung (wave 1A, phase0-sync §3.3).

Mọi giá trị giữ nguyên như chỗ dùng cũ — chỉ đặt tên. File trong phạm vi
wave 1A đã thay thế tại chỗ dùng; các file ngoài phạm vi (routers,
services, workers...) giữ literal cũ, wave chủ quản thay sau.
"""

from __future__ import annotations

# --- HTTP timeout ---------------------------------------------------------
# Timeout gọi Keycloak (admin + login + OIDC), httpx.Client.
HTTP_TIMEOUT_SECONDS = 15.0
# Timeout urllib: Turnstile siteverify / search Strapi / revalidate FE.
URLLIB_TIMEOUT_SECONDS = 10
# URL siteverify Cloudflare Turnstile.
TURNSTILE_SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

# --- JWT ------------------------------------------------------------------
JWT_ALGORITHM = "HS256"

# --- Worker ---------------------------------------------------------------
WORKER_INTERVAL_SECONDS = 30
CRM_MAX_ATTEMPTS = 5
EXPORT_MAX_ATTEMPTS = 3
CRM_WORKER_BATCH_LIMIT = 20
EXPORT_WORKER_BATCH_LIMIT = 5
# Backoff retry CRM: 2**attempts phút.
CRM_RETRY_BACKOFF_BASE_MINUTES = 2

# --- Redis ----------------------------------------------------------------
REDIS_KEY_PREFIX = "awing:be:"
REDIS_CIRCUIT_OPEN_SECONDS = 10.0
REDIS_WARN_MIN_INTERVAL_SECONDS = 60.0
REDIS_SOCKET_CONNECT_TIMEOUT_SECONDS = 0.5
REDIS_SOCKET_TIMEOUT_SECONDS = 1.0
DATA_CACHE_KEY_PREFIX = "data:"
RATE_LIMIT_KEY_PREFIX = "rl:"
KC_USER_CACHE_KEY_PREFIX = "kcuser:"
# (roles prefix chỉ dùng ở kc_cache.py, wave 2A gom sau.)

# --- Keycloak cache -------------------------------------------------------
KC_CACHE_MEM_MAX_ENTRIES = 5000
KC_TOKEN_EXPIRY_MARGIN_SECONDS = 30

# --- Rate limit -----------------------------------------------------------
RATE_LIMIT_MAX_BUCKETS = 10_000

# --- DB pool --------------------------------------------------------------
DB_POOL_SIZE = 5
DB_MAX_OVERFLOW = 10

# --- Upload CV / OIDC / token ---------------------------------------------
MAX_CV_BYTES = 5 * 1024 * 1024
CV_CHUNK_BYTES = 64 * 1024
CV_CONTENT_LENGTH_TOLERANCE_BYTES = 65_536
OAUTH_STATE_COOKIE_MAX_AGE_SECONDS = 600
OAUTH_STATE_BYTES = 16
ACTIVATION_TOKEN_BYTES = 32
RANDOM_PASSWORD_LENGTH = 12

# --- OTP ------------------------------------------------------------------
OTP_CODE_LENGTH = 6
OTP_CODE_MODULUS = 1_000_000

# --- Phân trang / export /v1/me -------------------------------------------
PAGE_LIMIT_MAX = 100
EXPORT_LIST_CAP = 1000
MAX_RESENDS_PER_DAY = 5

# --- Search Strapi --------------------------------------------------------
STRAPI_SEARCH_PAGE_SIZE = 100

# --- CORS (main.py) -------------------------------------------------------
CORS_ALLOW_METHODS = ["GET", "POST", "PATCH", "OPTIONS"]
CORS_ALLOW_HEADERS = ["*"]

# --- Envelope 422 (core/errors.py) ----------------------------------------
# Handler RequestValidationError chỉ đổi envelope cho path này; path khác
# ủy quyền cho handler mặc định của FastAPI.
VALIDATION_ERROR_PATH_PREFIXES = ("/v1", "/api")
