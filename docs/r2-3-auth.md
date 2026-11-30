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
| POST | `/v1/auth/login` | — (mật khẩu argon2id, xem dưới) |
| GET | `/v1/auth/activate?token=...` | — (kiểm tra link kích hoạt) |
| POST | `/v1/auth/activate` | — (kích hoạt + đặt mật khẩu mới) |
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
  đã chuyển đổi (pipeline BE 40b chuyển lúc verify) → LŨY ĐẲNG: trả tài
  khoản đã có (`linked:true`), kèm `password` thì ghi đè mật khẩu;
  email khác đã có tài khoản → 409 `ACCOUNT_EXISTS`; gửi `password`
  (tối thiểu 8 ký tự) → tạo tài khoản mới với `password_hash` argon2id. Không gửi password thì
  tạo tài khoản chưa đặt mật khẩu (`auth_provider='password'`,
  `password_hash` NULL) — đăng nhập mật khẩu trả 401 `PASSWORD_NOT_SET`
  cho tới khi đặt mật khẩu (qua link kích hoạt), đăng nhập OIDC
  link-by-email vẫn được.
  Lead đã verify + user cùng email đã tồn tại → LINK (200, `linked:true`),
  không tạo trùng. Sau chuyển đổi, `PATCH /api/leads/{id}` → 409
  `LEAD_CONVERTED`.
- `POST /v1/auth/login`: email chưa có tài khoản, tài khoản đã xoá hay
  sai mật khẩu đều → 401 `INVALID_CREDENTIALS` (không lộ user tồn tại
  hay không); tài khoản chưa đặt mật khẩu → 401 `PASSWORD_NOT_SET`;
  đúng → JWT BE 24h `{type:"user", sub:user_id, email}`. Rate limit
  5/phút/email. Không kiểm tra `email_verified` — tài khoản pipeline
  tạo ra đăng nhập được bằng mật khẩu ngẫu nhiên ngay cả khi chưa click
  link kích hoạt.

## Pipeline tạo tài khoản tự động từ lead (BE 40b — 30/11/2026)

Mật khẩu hash **argon2id qua argon2-cffi** (tran chốt 30/11/2026),
params mặc định của lib (time_cost=3, memory_cost=64 MiB, parallelism=4);
xem `app/passwords.py`.

**Trigger:** `POST /api/leads/{id}/verify` thành công lần đầu (chuyển từ
chưa xác thực sang đã xác thực) — không phải lúc nhập form (phải chứng
minh sở hữu email bằng OTP trước). Lead đã xác thực verify lại để lấy
token mới thì pipeline không chạy lại.

**Luồng:**
1. Chưa có user với email lead → tạo tài khoản (status `active` ngay,
   `email_verified=0`): mật khẩu ngẫu nhiên **12 ký tự chữ+số** (module
   `secrets`), hash argon2id rồi lưu; tạo token kích hoạt
   (`secrets.token_urlsafe(32)`, chỉ lưu SHA-256 hash trong bảng
   `account_activation_tokens`, hạn `ACTIVATION_LINK_TTL_DAYS` = 7 ngày,
   dùng 1 lần); gửi email (fake log hiện tại, SES sau này) gồm mật khẩu
   tạm thời + link `{FRONTEND_ORIGINS[0]}/account/activate?token=<raw>`.
   Mật khẩu ngẫu nhiên đăng nhập được ngay cả khi chưa click link.
2. Đã có user → chỉ LINK (dùng chung `convert_lead`), KHÔNG gửi email
   mật khẩu, KHÔNG ghi đè `password_hash` của họ.
3. Pipeline lỗi (gửi email lỗi...) không làm verify fail: lỗi được log,
   verify vẫn 200 (xem `app/accounts_service.py::run_account_pipeline`).
   Lưu ý: nếu email gửi thất bại, tài khoản + token đã lưu nhưng user
   chưa nhận được mật khẩu — chưa có endpoint gửi lại (follow-up).

**Endpoint kích hoạt:**
- `GET /v1/auth/activate?token=...` → 200 `{email}` khi token hợp lệ;
  token lạ → 404 `ACTIVATION_TOKEN_NOT_FOUND`; đã dùng → 410
  `ACTIVATION_LINK_USED`; hết hạn → 410 `ACTIVATION_LINK_EXPIRED`.
- `POST /v1/auth/activate` `{token, new_password}` (mật khẩu mới tối
  thiểu 8 ký tự, ngắn hơn → 422) → `email_verified=true` + đặt mật khẩu
  mới + đánh dấu token đã dùng → 200 `{activated:true, email}`. Token
  gắn với đúng 1 `user_id` nên không kích hoạt hộ tài khoản khác được.
- Rate limit cả hai: 5/phút/IP (token là bí mật duy nhất trong request
  nên giới hạn theo IP — chống đoán token).

**Hợp đồng FE cho `/account/activate` (chưa làm — FE main đang strip
để rebuild theo Figma, UI làm sau):** trang đọc `?token=` từ URL →
gọi `GET /v1/auth/activate?token=` để kiểm tra (hết hạn/đã dùng thì
hiện lỗi tương ứng + nút gửi lại — endpoint gửi lại chưa có) → form
nhập mật khẩu mới (tối thiểu 8 ký tự) → gọi `POST /v1/auth/activate`
→ thành công thì chuyển sang `/signin` (đăng nhập bằng mật khẩu mới).

**Việc còn lại:** trang FE `/account/activate`; endpoint gửi lại email
kích hoạt (khi email gửi lỗi hoặc link hết hạn); email thật (SES —
quyết định #4 chưa chốt, hiện fake log).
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
ACTIVATION_LINK_TTL_DAYS=7   # pipeline BE 40b: link kích hoạt hết hạn sau 7 ngày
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
   → verify → tài khoản tự tạo (pipeline BE 40b) + email mật khẩu tạm thời
   + link kích hoạt (đọc từ log BE) → `POST /v1/accounts` với lead token
   → 201 + user JWT (lũy đẳng, `linked:true`) → `GET /v1/me` → 200;
   `PATCH /api/leads/{id}` → 409 `LEAD_CONVERTED`.
