# Docker Compose + Kubernetes — BE (FastAPI + Postgres)

Tài liệu này mô tả cách chạy BE trong Docker Compose (BE + redis-be +
Keycloak) và chuẩn bị deploy BE lên k8s. Trước đây BE chạy trên host,
ngoài Compose (xem SETUP.md §5 repo FE) — cách đó là split-brain
(FE/Strapi trong Compose gọi BE qua `host.docker.internal`, BE gọi
Redis/Keycloak qua `localhost`); compose trong repo này thay thế hẳn.

## 0. Cấu trúc hiện tại — đã phù hợp chưa?

| Thành phần | Ở đâu | Nhận xét |
|---|---|---|
| BE (FastAPI + Postgres) | Compose `be` + `be-db` / k8s Deployment `be` | ✅ `DATABASE_URL` (Secret prod). PVC chỉ exports/uploads. Xem [postgres-data-api.md](postgres-data-api.md). |
| Redis BE (`redis-be`) | Compose này / k8s `redis.yaml` (StatefulSet) | ✅ Đã có manifest k8s (StatefulSet 1 replica, AOF, noeviction, PVC 1Gi, password từ Secret). |
| Keycloak | Compose này / k8s `keycloak.yaml` + `keycloak-db.yaml` | ✅ Đã có manifest k8s (Deployment `start --import-realm`, `KC_HOSTNAME=https://auth.awing.cloud`, keycloak-db Postgres StatefulSet + PVC 2Gi, Ingress `auth.awing.cloud` + TLS). |
| FE (Next.js) | FE compose (repo FE_inventory) | ✅ Cùng mạng `awing` với compose này (xem §1). FE gọi BE qua `BACKEND_URL=http://be:8000` (tên service, không còn `host.docker.internal`). |
| Strapi | FE compose (repo FE_inventory) | ✅ Cùng mạng `awing`. BE gọi Strapi qua `STRAPI_URL=http://strapi:1337` (tìm kiếm + webhook revalidate ngược). |

Kết luận: cấu trúc đã phù hợp cho **dev/local + staging 1 node** —
BE + Redis + Keycloak đều đã có compose và manifest k8s, FE/Strapi
nối vào qua mạng chung `awing` (compose) hoặc tên service trong
cluster (k8s). Muốn chạy production đa node thì phải tách 2 worker
trong tiến trình (CRM, export) ra khỏi BE trước — BE đã chạy Postgres,
không còn rào cản SQLite.

Biến FE `.env` nào hết dùng sau đợt này: FE compose không còn
`redis-be`/`keycloak`/`keycloak-db` nên 8 biến sau trong FE `.env`
không còn service nào đọc — chuyển chúng sang BE `.env` (đã có sẵn
trong `.env.example` của BE repo) rồi có thể bỏ khỏi FE `.env`:
`REDIS_BE_PASSWORD`, `KEYCLOAK_DB_NAME`, `KEYCLOAK_DB_USER`,
`KEYCLOAK_DB_PASSWORD`, `KEYCLOAK_ADMIN_USER`,
`KEYCLOAK_ADMIN_PASSWORD`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`.
(Không tự xóa file `.env` của FE ở đây — chủ repo tự dọn khi chắc.)

## 1. Quickstart — docker compose

```bash
cd BE_inventory
cp .env.example .env   # điền các secret (xem dưới)
# BẮT BUỘC: thêm dòng này vào /etc/hosts trên máy chạy (xem §2):
#   127.0.0.1 keycloak
docker compose up --build
```

### Mạng chung `awing` với FE compose

Compose này ĐỊNH NGHĨA network `awing` (bridge, `name: awing`); FE
compose join nó dạng `external: true`. Thứ tự chạy:

```bash
# Cách 1 (khuyên dùng): chạy BE compose trước — network tự được tạo.
docker compose up --build -d          # trong BE_inventory
cd ../FE_inventory && docker compose up --build -d

# Cách 2: tạo network tay 1 lần rồi chạy compose nào trước cũng được.
docker network create awing
```

Nhờ mạng chung: service `be` gọi Strapi/FE bằng tên service
(`http://strapi:1337`, `http://frontend:3000`); FE/Strapi gọi BE bằng
`http://be:8000` — **không còn `host.docker.internal` ở bên nào**.
`docker compose down` không xoá network `awing` (network external
với FE compose, và BE compose định nghĩa dạng named nên `down` giữ
lại); muốn xoá hẳn: `docker network rm awing` khi cả 2 compose đều dừng.

Seed dữ liệu mẫu: tự chạy lúc BE khởi động (`init_db` → `services/seed.ensure_seed`,
đọc CSV trong `scripts/data/`; fact/MV do pipeline ngoài BE) — không còn script
import riêng. Smoke: curl localhost:8000/v1/meta

Kiểm tra:

```bash
curl http://localhost:8000/                 # {"status":"ok","service":"awing-backend"}
curl http://localhost:8000/v1/meta          # meta Data API (guest)
curl http://localhost:8080/realms/awing/.well-known/openid-configuration | head -c 300
docker compose ps                             # be + redis-be + keycloak-db + keycloak đều healthy
```

Dừng: `docker compose down` (giữ volume). Xoá hết dữ liệu:
`docker compose down -v` (xoá cả be-data, redis-be-data, keycloak-db-data).

### Secret bắt buộc trong `.env`

| Biến | Lấy ở đâu |
|---|---|
| `JWT_SECRET` | Sinh ngẫu nhiên (`openssl rand -base64 32`). Thiếu là BE từ chối chạy (fail-closed). |
| `REDIS_BE_PASSWORD` | Tự đặt (ký tự URL-safe: không `@ : / # ?` vì còn nhúng vào `REDIS_URL`). Thiếu là compose lỗi ngay. |
| `KEYCLOAK_DB_PASSWORD` | Tự đặt (DB của Keycloak). Thiếu là compose lỗi ngay. |
| `KEYCLOAK_ADMIN_PASSWORD` | Tự đặt (tài khoản admin Keycloak). Thiếu là compose lỗi ngay. |
| `KEYCLOAK_CLIENT_SECRET` | Admin Console Keycloak → Clients → `awing-web` → Credentials (sau khi import realm). |
| `KEYCLOAK_SERVICE_CLIENT_SECRET` | Admin Console Keycloak → Clients → `awing-be` → Credentials. |
| `STRAPI_WEBHOOK_SECRET` | Phải trùng `STRAPI_WEBHOOK_SECRET` trong FE `.env`. |
| `REVALIDATE_SECRET` | Phải trùng `REVALIDATE_SECRET` trong FE `.env`. |

Các giá trị còn lại trong `.env.example` đã có default chạy được local
(`EMAIL_PROVIDER=fake`, OTP, rate limit...). Xem
`.env.example` mục "Chạy bằng docker compose" để biết giá trị tên
service cần đổi so với chạy host.

### Bảng cổng (host)

| Cổng | Service | Ghi chú |
|---|---|---|
| 8000 | BE (FastAPI) | `GET /` healthcheck. |
| 6380 | redis-be | Map 6380:6379 (tránh đụng 6379 Redis FE). |
| 8080 | Keycloak | Admin Console: http://localhost:8080/admin (user `KEYCLOAK_ADMIN_USER`, mặc định `admin`). |

### ⚠️ Đã gỡ redis-be/Keycloak khỏi FE compose

FE compose (repo FE_inventory) trước đây cũng có `redis-be` (6380) +
`keycloak` (8080) + `keycloak-db` riêng — chạy cả hai compose cùng
lúc sẽ đụng cổng và sinh ra 2 Keycloak cùng realm `awing` (2 DB khác
nhau, token/session lệch nhau, debug rất khó). **Đã xóa cả 3 service
đó khỏi FE compose** (chỉ còn redis FE cache, postgres, strapi,
frontend); **compose BE là chủ sở hữu duy nhất của redis-be +
Keycloak** từ giờ. Hai compose nối nhau qua mạng chung `awing`
(xem trên), không còn đụng độ cổng nào nữa.

### Realm — nguồn thật vẫn là FE repo

`keycloak/realm-awing.json` ở đây là bản COPY byte-identical từ
`FE_inventory/keycloak/realm-awing.json` (kiểm chứng bằng sha256).
FE repo vẫn là nguồn thật của realm; khi sửa realm (client, role,
redirect URI...) thì copy lại sang đây — đồng bộ tay cho tới khi có
bước CI. Lưu ý: Keycloak chỉ import realm khi DB keycloak-db còn
trống; realm đã tồn tại thì `--import-realm` bị bỏ qua — sửa realm
sau đó làm trong Admin Console hoặc xoá volume `keycloak-db-data`
để import lại.

## 2. Keycloak OIDC — vì sao cần `127.0.0.1 keycloak` trong /etc/hosts

Đây là điểm khó nhất của compose này:

1. BE gọi Keycloak phía server (discovery/token/userinfo/Admin API)
   qua `KEYCLOAK_URL=http://keycloak:8080` (tên service trong mạng
   compose — từ container BE, `keycloak` resolve ra IP container
   Keycloak).
2. Trình duyệt cũng phải tới được **cùng URL đó** qua authorize
   redirect: endpoint authorize/token/userinfo lấy từ discovery
   document, mà discovery document quảng cáo URL theo `KC_HOSTNAME`.
3. Vì vậy `KC_HOSTNAME=http://keycloak:8080` + trình duyệt phải
   resolve được `keycloak` → thêm `127.0.0.1 keycloak` vào
   `/etc/hosts` trên máy chạy (trình duyệt → 127.0.0.1:8080, cổng
   Keycloak publish ra host). **Bước /etc/hosts là bước tay, không
   thể tự động trong compose** — quên bước này thì login OIDC fail
   (trình duyệt không resolve được `keycloak`, hoặc discovery trả
   URL `localhost` mà BE trong container không tới được).

Production: đổi `command` Keycloak thành `start` +
`KC_HOSTNAME=https://<domain-thật>` + TLS ở reverse proxy; lúc đó
trình duyệt dùng domain thật, không cần /etc/hosts nữa. `KC_HOSTNAME`
trong compose này vẫn là `http://keycloak:8080` (dev parity).
Trên k8s đã làm sẵn theo hướng đó (`k8s/keycloak.yaml`:
`start --import-realm`, `KC_HOSTNAME=https://auth.awing.cloud`,
Ingress `auth.awing.cloud` + TLS) — xem §5 (OIDC trên k8s).

## 3. Ràng buộc — 1 replica, không scale ngang

BE dùng Postgres (`DATABASE_URL`, schema `awing`) + 2 worker nền chạy trong
tiến trình (`crm_worker`, `export_worker` — xem `app/main.py: lifespan`).
Phase 2A: driver async — cả `DATABASE_URL` và `ACMBASE_URL` dùng scheme
`postgresql+asyncpg://` (Secret thật còn `+psycopg` phải đổi khi deploy).
Không còn ETL scheduler nào trên BE (ETL ở ngoài, pipeline/DWH). Hệ quả:

- Compose: chỉ 1 container `be`. Không `docker compose up --scale be=2`.
- k8s: Deployment `replicas: 1`, `strategy: Recreate` (KHÔNG
  RollingUpdate — 2 pod cùng lúc sẽ double-run worker trong tiến trình),
  PVC `ReadWriteOnce`, KHÔNG HPA.
- Muốn scale ngang thì phải tách 2 worker trong tiến trình ra khỏi BE
  trước (việc khác, không làm ở đây) — lúc đó mới bỏ được Recreate/RWO.

## 4. Deploy BE lên k8s — flow

### 4.0. Điều kiện tiên quyết trên cluster (làm 1 lần)

- [ ] Cluster k3s đang chạy + Ingress controller NGINX đã cài
      (Ingress `be`/`keycloak` dùng `ingressClassName: nginx`).
- [ ] **cert-manager đã cài** + ClusterIssuer `letsencrypt-prod`
      đã tạo (2 Ingress đều ghi annotation này và TLS active).
      Chưa cài thì bỏ block `tls` + annotation cert-manager ở cả 2
      Ingress đi và chạy HTTP tạm thời — OIDC vẫn chạy nhưng trình
      duyệt sẽ cảnh báo/không tin chứng chỉ tự ký (xem §5).
- [ ] DNS: `api.awing.cloud` + `auth.awing.cloud` trỏ về IP public của
      Ingress controller (A record, hoặc CNAME về LB hostname).
- [ ] StorageClass `csi-cephfs-sc` có sẵn (`k8s/pvc.yaml` và 3
      volumeClaimTemplates để `storageClassName: csi-cephfs-sc`).

### 4.1. Build + push image lên registry riêng

Image BE build/push lên registry riêng của dự án
(`registry.awing.vn/awing-dev/pmo-web-be`), tag = số build CI
(`$BUILD_NUMBER`). Manifest ghi sẵn tag `$BUILD_NUMBER` — CI thay
bằng số thật sau `render.py` (sed trên `k8s/all-staging.yaml`) rồi mới apply.

```bash
# 1. Login 1 lần trên máy build/CI:
echo <password> | docker login registry.awing.vn -u <username> --password-stdin

# 2. Build + push, tag = số build (không dùng :latest cho production):
cd BE_inventory
docker build -t registry.awing.vn/awing-dev/pmo-web-be:$BUILD_NUMBER .
docker push registry.awing.vn/awing-dev/pmo-web-be:$BUILD_NUMBER
```

Pod kéo image bằng `imagePullSecrets: registry-dev-secret` (Secret
`docker-registry`, server `registry.awing.vn`, tạo tay trong namespace
`awing` trước khi apply — xem `k8s/deployment.yaml`).

### 4.2. Tạo Secret THẬT (3 Secret)

Cả 3 file Secret trong `k8s/` chỉ là template placeholder
`CHANGE_ME_*` — **KHÔNG apply nguyên trạng**:

```bash
kubectl create secret generic be-secret -n pmo-dev \
  --from-literal=DATABASE_URL="postgresql+asyncpg://awing:<mat-khau>@be-db.pmo-dev.svc.cluster.local:5432/awing" \
  --from-literal=ACMBASE_URL="postgresql+asyncpg://<acm-user>:<mat-khau>@<acm-host>:5432/acm" \
  --from-literal=BE_DB_PASSWORD="<mat-khau-postgres-be>" \
  --from-literal=JWT_SECRET="$(openssl rand -base64 32)" \
  --from-literal=MCP_ADMIN_KEY="$(openssl rand -base64 32)" \
  --from-literal=KEYCLOAK_CLIENT_SECRET="..." \
  --from-literal=KEYCLOAK_SERVICE_CLIENT_SECRET="..." \
  --from-literal=REDIS_URL="redis://:<mat-khau>@redis-be.pmo-dev.svc.cluster.local:6379/0" \
  --from-literal=STRAPI_WEBHOOK_SECRET="<trung-voi-fe>" \
  --from-literal=REVALIDATE_SECRET="<trung-voi-fe>" \
  --from-literal=TURNSTILE_SECRET=""
kubectl create secret generic redis-secret -n pmo-dev \
  --from-literal=REDIS_BE_PASSWORD="<cung-mat-khau-nhu-trong-REDIS_URL>"
kubectl create secret generic keycloak-secret -n pmo-dev \
  --from-literal=KEYCLOAK_DB_PASSWORD="$(openssl rand -base64 24)" \
  --from-literal=KEYCLOAK_ADMIN_PASSWORD="$(openssl rand -base64 24)"
# (rồi xoá 3 file secret khỏi k8s/kustomization.yaml, hoặc giữ file
#  nhưng không apply — tránh ghi đè Secret thật bằng placeholder)
```

Lưu ý: `REDIS_BE_PASSWORD` trong `redis-secret` phải TRÙNG mật khẩu
nhúng trong `REDIS_URL` của `be-secret` (ký tự URL-safe, không
`@ : / # ?`). `ACMBASE_URL` là Postgres EXTERNAL ngoài cụm, CHỈ phục vụ
API v1, CHỈ ĐỌC — **ACM không có bảng dữ liệu, chỉ có function gọi dữ
liệu** (quyết định 2026-12-04); có thể bỏ dòng `ACMBASE_URL` khỏi lệnh
trên (để trống → /v1 đọc fallback từ `DATABASE_URL`), nhưng `DATABASE_URL`
là bắt buộc — BE không khởi động được nếu thiếu. Gộp DB được: đặt
`ACMBASE_URL` = `DATABASE_URL` (cùng DB, schema `awing` + `reporting`
tách bạch; sync tự probe function `reporting.*` trước khi chạy). `KEYCLOAK_CLIENT_SECRET` /
`KEYCLOAK_SERVICE_CLIENT_SECRET` lấy trong Admin Console Keycloak
(Clients → `awing-web` / `awing-be` → Credentials) sau khi Keycloak
lên và import realm xong — tạo 2 secret này SAU bước 4.3 cũng được,
nhưng BE sẽ trả 503 cho các thao tác tài khoản cho tới khi có đủ.

### 4.3. Apply

```bash
# Apply 1 file duy nhất (staging, namespace pmo-dev)
# (render trước nếu vừa sửa manifest gốc: python3 k8s/render.py)
kubectl apply -f k8s/all-staging.yaml
```

### 4.4. Kiểm tra

```bash
kubectl -n pmo-dev get pods,svc,pvc,ingress
kubectl -n pmo-dev exec deploy/be -- python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/').read())"
kubectl -n pmo-dev port-forward svc/be 8000:8000 &
curl http://localhost:8000/v1/meta
# Keycloak + OIDC: xem §5 — kiểm tra discovery, login direct grant
# và login OIDC end-to-end qua FE.
```

### Manifest k8s có gì (`k8s/`)

| File | Nội dung |
|---|---|
| `namespace.yaml` | Namespace `pmo-dev`. |
| `deployment.yaml` | BE: replicas 1, Recreate, image `registry.awing.vn/awing-dev/pmo-web-be:$BUILD_NUMBER` (CI thay số thật sau render), probes `GET /`, resources 250m/512Mi → 500m/1Gi, runAsNonRoot, PVC `/data` + emptyDir `/tmp`, fallback `hostAliases` OIDC (comment, xem §5). |
| `service.yaml` | ClusterIP `be:8000` (chỉ trong cluster). |
| `pvc.yaml` | RWO 1Gi, storageClassName `csi-cephfs-sc`. |
| `configmap.yaml` | Chỉ biến KHÔNG secret — `KEYCLOAK_URL=https://auth.awing.cloud` (public, §5) + `KEYCLOAK_ADMIN_URL` nội bộ, FE/Strapi URL, ETL, OTP, rate limit... |
| `secret.yaml` | TEMPLATE placeholder `CHANGE_ME_*` — tạo Secret thật trước khi apply (§4.2). `DATABASE_URL` trỏ service `be-db` + key `BE_DB_PASSWORD` cho Postgres BE. |
| `redis-secret.yaml` | TEMPLATE placeholder — `REDIS_BE_PASSWORD` cho Redis BE. |
| `keycloak-secret.yaml` | TEMPLATE placeholder — `KEYCLOAK_DB_PASSWORD` + `KEYCLOAK_ADMIN_PASSWORD`. |
| `redis.yaml` | Redis BE: StatefulSet 1 replica (AOF, 512MB, noeviction, requirepass từ Secret) + Service ClusterIP `redis-be:6379` + PVC RWO 1Gi. |
| `keycloak-db.yaml` | Postgres Keycloak: StatefulSet 1 replica + Service `keycloak-db:5432` + PVC RWO 2Gi. |
| `be-db-schema.yaml` | ConfigMap `be-db-schema`: nội dung `db/awing_schema.sql` (GENERATED bằng script, không sửa tay) — mount vào initdb.d của be-db. |
| `be-db.yaml` | Postgres BE (facts /v1): StatefulSet 1 replica + Service `be-db:5432` + PVC RWO 2Gi, mật khẩu từ `be-secret` (`BE_DB_PASSWORD`), schema init từ ConfigMap `be-db-schema` (chỉ chạy lần đầu khi PVC trống). |
| `keycloak.yaml` | Keycloak: ConfigMap realm (copy byte-identical từ FE repo) + Deployment `start --import-realm` (`KC_HOSTNAME=https://auth.awing.cloud`, strict, probes `:9000/health/ready`, 500m/1Gi → 1/2Gi) + Service `keycloak:8080` + Ingress `auth.awing.cloud` + TLS `keycloak-tls`. |
| `ingress.yaml` | BE: host `api.awing.cloud`, TLS `be-tls` (cert-manager `letsencrypt-prod`). OIDC callback đi qua BFF của FE, không qua ingress này. |
| `kustomization.yaml` | Gộp 14 manifest; `k8s/render.py` render ra file duy nhất `k8s/all-staging.yaml` (namespace `pmo-dev`) để `kubectl apply -f`. |

### 5 mục mở đợt trước — đã giải quyết

| # | Việc | Giải pháp |
|---|---|---|
| 1 | Shared network với FE compose | Network `awing`: BE compose định nghĩa, FE compose join dạng external; `be` ↔ `strapi`/`frontend` gọi nhau bằng tên service, không còn `host.docker.internal` (xem §1). |
| 2 | Registry + tag ảnh k8s | Registry riêng `registry.awing.vn/awing-dev/pmo-web-be`, tag `$BUILD_NUMBER` (số build CI, §4.1). Image pull bằng Secret `registry-dev-secret`. |
| 3 | Host Ingress + TLS | BE: `api.awing.cloud` + TLS `be-tls`; Keycloak: `auth.awing.cloud` + TLS `keycloak-tls`; cùng ClusterIssuer `letsencrypt-prod` (§4.0). |
| 4 | Keycloak/Redis trên k8s | Đã có manifest: `redis.yaml`, `keycloak-db.yaml`, `keycloak.yaml` + 2 Secret template (§4.3). |
| 5 | OIDC trên k8s | Hairpin qua Ingress (mặc định) + fallback `hostAliases` (§5 dưới). |

**Còn cần tran chốt trước khi lên k8s thật:**
- cert-manager đã cài trên cluster chưa (chưa thì TLS không cấp được).
- Tài khoản registry.awing.vn đã có chưa + Secret `registry-dev-secret` đã tạo trong namespace pmo-dev chưa (pod kéo image qua imagePullSecrets này).
- DNS `api.awing.cloud` + `auth.awing.cloud` đã trỏ về Ingress controller chưa.
- FE/Strapi đã có manifest k8s (`FE_inventory/k8s/`, 2026-12-03) với đúng
  tên service `frontend`/`strapi.pmo-dev.svc.cluster.local` nên
  `FRONTEND_URL`/`STRAPI_URL` trong ConfigMap nay là tên thật, không còn
  giả định. DNS cần thêm `awing.cloud` + `cms.awing.cloud` trỏ về
  Ingress controller.

## 5. OIDC trên k8s — hairpin + fallback

Bài toán: discovery document của Keycloak quảng cáo URL theo
`KC_HOSTNAME` (public `https://auth.awing.cloud`) nên authorize redirect
cho trình duyệt phải đúng domain public đó. BE trong pod cũng dùng
chính URL public này cho discovery/token/userinfo
(`KEYCLOAK_URL=https://auth.awing.cloud` trong ConfigMap) — tức là
traffic từ pod đi ra Ingress LB rồi quay lại (hairpin). Ngược lại,
Admin API (tạo/tìm/đọc user, reset password) không cần qua public:
`KEYCLOAK_ADMIN_URL=http://keycloak.pmo-dev.svc.cluster.local:8080`
đi thẳng trong cluster.

### Mặc định: hairpin qua Ingress LB

- Pod BE → `https://auth.awing.cloud` → DNS public → IP public của
  Ingress LB → NGINX terminate TLS (cert `keycloak-tls`) → route
  sang Service `keycloak:8080` (HTTP nội bộ).
- Chạy được trên Hetzner k3s khi LB public tới được từ pod (thường
  được với Hetzner LB / MetalLB + public IP). Kiểm tra từ trong pod:
  ```bash
  kubectl -n pmo-dev exec deploy/be -- python -c \
    "import urllib.request, json; print(json.loads(urllib.request.urlopen('https://auth.awing.cloud/realms/awing/.well-known/openid-configuration').read())['issuer'])"
  # phải in: https://auth.awing.cloud/realms/awing
  ```
- Sau đó kiểm tra OIDC end-to-end: login direct grant
  (`POST /v1/auth/login`) + login OIDC qua FE (FE phải trỏ BE k8s
  qua `BACKEND_URL`, redirect URI `awing-web` phải có domain FE thật
  trong realm — thêm trong Admin Console nếu chưa có).

### Fallback: `hostAliases` (khi hairpin không chạy được)

Nếu pod không tới được IP public của LB (VD LB chỉ listen trên
interface public, pod ra ngoài bị chặn), bật fallback trong
`k8s/deployment.yaml`: bỏ comment block `hostAliases` + điền IP
ClusterIP của **Ingress controller**:

```bash
kubectl get svc -n ingress-nginx ingress-nginx-controller \
  -o jsonpath='{.spec.clusterIP}'
```

Rồi điền IP đó vào `hostAliases` (map `auth.awing.cloud` → IP đó) và
apply lại Deployment. Khi đó pod BE → `https://auth.awing.cloud` →
ClusterIP của NGINX → NGINX terminate TLS → `keycloak:8080`.

**Vì sao KHÔNG map sang ClusterIP của service `keycloak`:** BE nói
TLS tới cổng 443 (URL `https://auth.awing.cloud` từ discovery), mà
service `keycloak` chỉ có cổng 8080 HTTP (TLS nằm ở Ingress) — map
thẳng vào đó sẽ gửi TLS handshake vào cổng HTTP thuần và fail. Chỉ
Ingress controller mới terminate TLS (cert-manager) rồi route sang
`keycloak:8080`. IP ClusterIP có thể đổi khi cài lại controller nên
đây chỉ là fallback, không phải mặc định.

## 6. Checklist lần chạy đầu tiên (máy tran)

- [ ] `cp .env.example .env`, điền đủ 8 secret (§1).
- [ ] Thêm `127.0.0.1 keycloak` vào `/etc/hosts`.
- [ ] `docker compose up --build` → cả 4 service healthy.
- [ ] Seed DB + kiểm tra `GET /`, `/v1/meta`, discovery Keycloak (§1).
- [ ] Login thử 1 tài khoản (direct grant + OIDC) qua FE chạy trong
      FE compose (`BACKEND_URL=http://be:8000` trên mạng chung `awing`).
- [ ] FE compose cũ đã gỡ `redis-be`/`keycloak` — không còn gì để tắt
      tay, chỉ cần pull FE repo mới rồi `docker compose up --build`.
