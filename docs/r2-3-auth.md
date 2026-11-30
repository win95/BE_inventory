# R2-3 — Đăng nhập + tài khoản (BE 39–42)

Thiết kế đầy đủ: `~/workspace/your_files/kien-truc-dong-bo-lead-user/kien-truc-dong-bo-lead-user.md`
(kế hoạch tổng: `ke-hoach-api-data-user-r1-r4/ke-hoach-api-data-user-r1-r4.md` §2 R2-3).

## Nguyên tắc

- **Một người = một danh tính, email là khoá nghiệp vụ.** `users.email`
  UNIQUE (migration kiểm tra trùng TRƯỚC khi tạo UNIQUE — có trùng thì
  báo lỗi rõ ràng, không tự gộp).
- **Lead và User là 2 bảng riêng, link bằng FK 2 chiều**
  (`users.lead_id`, `leads.converted_account_id` + `converted_at`).
- **Quyền mở khoá lưu ở server, key theo email** (`unlock_grants`:
  UNIQUE(email, dimension, value)) — đổi từ lead token sang JWT user
  vẫn giữ nguyên quyền ("Như lúc đã mở").
- **Sau chuyển đổi, users là nguồn thật**; lead là mirror + cập nhật CRM.
- **Đồng bộ = 1 transaction DB + CRM qua `crm_outbox`, không gọi CRM
  đồng bộ.** Lưu ý kỹ thuật: `crm.queue_outbox` tự commit — trong
  transaction chuyển đổi/sửa hồ sơ phải INSERT trực tiếp vào
  `crm_outbox` rồi commit một lần ở cuối, nếu không lỗi ở bước sau
  không rollback được bước trước.
- **Quyền chỉ tích lũy (BẢN ĐỀ XUẤT, tran chưa duyệt):** sửa profile
  thêm ngành/khu vực mới thì seed grant mới, không thu hồi grant cũ.

## Endpoint

| Method | Endpoint | Auth |
|---|---|---|
| GET | `/api/auth/keycloak` | — (503 nếu chưa cấu hình) |
| GET | `/api/auth/keycloak/callback` | — |
| POST | `/v1/auth/login` | — (501: mật khẩu đang để sau) |
| POST | `/v1/accounts` | Lead token |
| GET / PATCH | `/v1/me` | JWT user |
| GET / POST | `/v1/me/views` | JWT user |
| DELETE | `/v1/me/views/{id}` | JWT user |
| GET | `/v1/me/history`, `/v1/me/documents` | JWT user |
| GET | `/v1/me/registrations`, `/v1/me/applications`, `/v1/me/newsletter` | JWT user |
| GET | `/v1/me/export?format=json\|csv` | JWT user |
| DELETE | `/v1/me` | JWT user |

- Không token → 401; token lead trên `/v1/me/*` → 403; token giả → 401.
- JWT user mới: `{type:"user", sub:user_id, email, account_type, exp 24h}`.
  JWT Google R1 (không có `type`, sub = google_sub) vẫn được chấp nhận
  là account (tương thích ngược) — xem `app/data_api/tiers.py`.
- `POST /v1/accounts`: lead chưa xác thực → 403 `LEAD_NOT_VERIFIED`;
  đã chuyển đổi → 409 `LEAD_ALREADY_CONVERTED`; email khác đã có tài
  khoản → 409 `ACCOUNT_EXISTS`; gửi `password` → 501
  `AUTH_PASSWORD_NOT_CONFIGURED` (chờ chốt lib hash argon2id vs scrypt).
  Không gửi password thì tạo tài khoản chưa đặt mật khẩu
  (`auth_provider='password'`, `password_hash` NULL) — lead token đã
  chứng minh sở hữu email qua OTP nên tạo được ngay; đăng nhập mật khẩu
  trả 501 cho tới khi có lib hash + luồng đặt mật khẩu, đăng nhập OIDC
  link-by-email vẫn được.
  Lead đã verify + user cùng email đã tồn tại → LINK (200, `linked:true`),
  không tạo trùng. Sau chuyển đổi, `PATCH /api/leads/{id}` → 409
  `LEAD_CONVERTED`.
- `GET /v1/me/history` đọc `data_access_log` — Data API (`/v1/*`)
  ghi một dòng cho mỗi lần gọi thành công của lead/user (kể cả cache hit),
  khách (không email) không ghi.

## Biến môi trường (`.env.example`)

```bash
KEYCLOAK_URL=http://localhost:8080   # từ góc BE (host)
KEYCLOAK_REALM=awing
KEYCLOAK_CLIENT_ID=awing-web
KEYCLOAK_CLIENT_SECRET=<secret của client awing-web trong Admin Console>
LOGIN_RATE_LIMIT_PER_MINUTE=5
REGISTER_RATE_LIMIT_PER_MINUTE=5
ME_PATCH_RATE_LIMIT_PER_MINUTE=5
```

Keycloak chạy trong Compose của FE repo (`docker-compose.yml`,
service `keycloak` + `keycloak-db`, realm import từ
`keycloak/realm-awing.json`). Client secret KHÔNG nằm trong repo —
lấy trong Admin Console (Clients → awing-web → Credentials) sau khi
import realm, rồi điền vào `.env` của BE.

## Live-verify trên máy tran (Keycloak thật — chưa verify ở VM này)

VM này không có Docker nên luồng Keycloak thật chưa chạy được ở đây
(code đã test bằng mock OIDC, xem `tests/test_r2_3_auth.py`).

1. `docker compose up -d` ở FE repo; chờ `docker compose ps keycloak`
   healthy; kiểm tra `curl http://localhost:8080/realms/awing`
   trả JSON (realm đã import).
2. Lấy client secret: Keycloak Admin Console
   `http://localhost:8080/admin` → Clients → awing-web → Credentials
   → điền `KEYCLOAK_CLIENT_SECRET` vào `.env` của BE, restart backend.
3. Mở `GET /api/auth/keycloak` (hoặc bấm nút đăng nhập ở FE khi có)
   → phải redirect tới
   `http://localhost:8080/realms/awing/protocol/openid-connect/auth?...`
   (không phải 503).
4. Đăng nhập bằng user test tạo trong Admin Console (Users → Add user,
   đặt password ở tab Credentials) → phải về lại FE kèm `?auth_token=`,
   token decode ra `{type:"user", sub:<id số>, email, exp 24h}`.
5. Gọi `GET /v1/me` với token đó → 200, đúng email; gọi với lead token
   → 403; không token → 401.
6. Luồng lead→tài khoản: tạo lead → OTP (đọc từ log BE, `EMAIL_PROVIDER=fake`)
   → verify → `POST /v1/accounts` với lead token → 201 + user JWT →
   `GET /v1/me` → 200; gọi lại `POST /v1/accounts` → 409;
   `PATCH /api/leads/{id}` → 409 `LEAD_CONVERTED`.
