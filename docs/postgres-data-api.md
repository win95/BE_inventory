# Postgres — BE chỉ đọc số liệu /v1

## Vai trò BE

| Thành phần | BE |
|------------|-----|
| `fact_*`, `agg_national_daily`, dim | **SELECT** (ORM + repos) |
| Populate fact, REFRESH MV | **Pipeline / DWH** (ngoài repo FastAPI) |
| Leads, CRM, `export_jobs` | Ghi Postgres (schema `awing`) |

DDL contract: `db/awing_schema.sql` (dev `be-db` init; prod do platform apply).

## Dev (Compose)

```bash
cp .env.example .env   # BE_DB_PASSWORD, JWT_SECRET, ...
docker compose up --build
# Seed dim tự chạy lúc BE boot (init_db -> services/seed.ensure_seed).
# Sau pipeline/SQL có fact:
curl localhost:8000/v1/meta
```

## Cache Redis (`redis-be`)

- Read-through: miss → Postgres → `cache.set` TTL (guest 24h, lead/account 1h).
- Invalidate: TTL hoặc bump `DATA_CACHE_VERSION` (`cache.clear()` hiện
  chưa có caller nào nối vào pipeline — pipeline load batch ở ngoài BE).
- Không còn ETL scheduler trên BE.

## Prod

- `DATABASE_URL` trong Secret — user **SELECT** trên object đọc + quyền ghi bảng nghiệp vụ.
- Phase 2A: cả 2 URL (`DATABASE_URL`, `ACMBASE_URL`) dùng scheme `postgresql+asyncpg://` (driver async) — Secret thật còn `+psycopg` phải đổi scheme khi deploy (xem `k8s/secret.yaml`).
- PVC `be-data` chỉ exports/uploads, không SQLite.