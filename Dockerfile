# AWING Backend — FastAPI + SQLite (xem docs/docker-k8s.md).
#
# Build:  docker build -t awing-be .
# Chạy:   docker compose up --build   (BE + redis-be + Keycloak)
#
# Lưu ý:
# - BE dùng SQLite (1 file) + 4 worker nền chạy trong tiến trình
#   (CRM, ETL scheduler, export) → chỉ chạy 1 replica, KHÔNG
#   scale ngang (xem k8s/deployment.yaml + docs/docker-k8s.md).
# - Image slim KHÔNG có curl/wget — healthcheck dùng python urllib,
#   không cài thêm gói chỉ vì healthcheck.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# User không phải root: uvicorn chạy bằng appuser. /data là mount point
# của volume be-data (SQLite + exports + uploads) — tạo trước trong image
# để named volume mới được khởi tạo với đúng owner (Docker copy nội dung
# + quyền của thư mục image vào volume mới).
RUN groupadd --system --gid 10001 appuser \
    && useradd --system --uid 10001 --gid appuser --home-dir /app appuser \
    && mkdir -p /data /app \
    && chown -R appuser:appuser /app /data

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY scripts/ ./scripts/
# Schema DDL: app/migrate.py áp file này lúc boot (và `python -m app.migrate`).
COPY db/ ./db/

USER appuser

EXPOSE 8000

# GET / trả {"status": "ok"} (app/main.py: health). Dùng PORT nếu có.
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://localhost:' + os.environ.get('PORT', '8000') + '/')"

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
