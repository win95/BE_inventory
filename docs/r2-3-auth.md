# R2-3 — Đăng nhập + tài khoản (BE 39–42)

Thiết kế đầy đủ: `~/workspace/your_files/kien-truc-dong-bo-lead-user/kien-truc-dong-bo-lead-user.md`
(kế hoạch tổng: `ke-hoach-api-data-user-r1-r4/ke-hoach-api-data-user-r1-r4.md` §2 R2-3).

## Nguyên tắc

- **Một người = một danh tính, email là khoá nghiệp vụ.** BE 40c: email
  vẫn là khoá nghiệp vụ, nhưng tài khoản nằm ở Keycloak (không còn
  bảng `users`/`user_identities` — xem §BE 40c). Link lead → tài khoản
  bằng `leads.converted_keycloak_sub` (UUID) + email.
- **Quyền mở khoá lưu ở server, key theo email** (`unlock_grants`:
  UNIQUE(email, dimension, value)) — đổi từ lead token sang JWT user
  vẫn giữ nguyên quyền ("Như lúc đã mở").
- **Sau chuyển đổi, Keycloak attributes là nguồn thật cho hồ sơ**;
  lead là mirror + cập nhật CRM. Mọi bảng BE key bằng email (không còn
  cột `user_id` nào — sub UUID không nhét được vào INTEGER).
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
| POST | `/v1/auth/login` | — (direct grant Keycloak, xem dưới) |
| POST | `/v1/auth/logout` | JWT (user hoặc lead) — thu hồi token |
| POST | `/v1/auth/resend-activation` | — (gửi lại email kích hoạt) |
| POST | `/v1/auth/forgot-password` | — (quên mật khẩu) |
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
- JWT user mới: `{type:"user", sub:<keycloak-sub UUID>, email, account_type, jti, exp 24h}`
  (`jti` — Redis `redis-be`, 01/12/2026 — id duy nhất để thu hồi token
  qua denylist; JWT lead cũng có `jti`). JWT cũ không có claim `type`
  (Google R1) KHÔNG còn được chấp nhận
  (BE 40c xoá luồng Google — token 24h cũ cũng đã hết hạn từ lâu).
- `POST /v1/accounts`: lead chưa xác thực → 403 `LEAD_NOT_VERIFIED`;
  đã chuyển đổi (pipeline BE 40b chuyển lúc verify) → LŨY ĐẲNG: trả tài
  khoản đã có (`linked:true`), kèm `password` thì đặt lại mật khẩu
  Keycloak; email khác đã có tài khoản → 409 `ACCOUNT_EXISTS`; gửi
  `password` (tối thiểu 8 ký tự) → tạo tài khoản Keycloak mới với mật
  khẩu đó. Không gửi password thì tạo tài khoản Keycloak chưa đặt mật
  khẩu — đăng nhập mật khẩu trả 401 `INVALID_CREDENTIALS` cho tới khi
  đặt mật khẩu (qua link kích hoạt), đăng nhập OIDC link-by-email vẫn
  được. Lead đã verify + user cùng email đã tồn tại → LINK (200,
  `linked:true`), không tạo trùng. Sau chuyển đổi, `PATCH /api/leads/{id}` → 409
  `LEAD_CONVERTED`.
- `POST /v1/auth/login`: BE gọi Keycloak token endpoint grant `password`
  (direct grant, client awing-web) rồi gọi userinfo lấy email + roles →
  phát BE JWT 24h. Email chưa có tài khoản, tài khoản chưa đặt mật khẩu
  hay sai mật khẩu đều → 401 `INVALID_CREDENTIALS` (không lộ user tồn
  tại hay không); Keycloak lỗi/chưa cấu hình → 503
  `KEYCLOAK_UNAVAILABLE`. Rate limit 5/phút/email+IP (key
  `login:<email>:<ip>`); OIDC authorize/callback dùng key IP-only riêng
  (`keycloak-login:<ip>`). Không kiểm tra
  `email_verified` — tài khoản pipeline tạo ra đăng nhập được bằng mật
  khẩu ngẫu nhiên ngay cả khi chưa click link kích hoạt.
- `POST /v1/auth/logout`: cần Bearer BE JWT hợp lệ; ghi `jti` vào
  denylist trên Redis (TTL = thời gian còn lại của JWT) → token cũ 401
  ngay ở cả `/v1/me/*` lẫn `/v1/*`. Không token / token sai → 401.
  Token hợp lệ nhưng không có `jti` (phát trước 01/12/2026) → vẫn 200.
  Lũy đẳng: gọi lại với token đã thu hồi vẫn 200.

## Pipeline tạo tài khoản tự động từ lead (BE 40b — 30/11/2026; BE 40c chuyển sang Keycloak)

BE 40c: mật khẩu nằm ở Keycloak — BE không hash gì nữa
(`app/passwords.py` đã xoá, argon2-cffi ra khỏi requirements.txt).

**Trigger:** `POST /api/leads/{id}/verify` thành công lần đầu (chuyển từ
chưa xác thực sang đã xác thực) — không phải lúc nhập form (phải chứng
minh sở hữu email bằng OTP trước). Lead đã xác thực verify lại để lấy
token mới thì pipeline không chạy lại.

**Luồng (BE 40c: tài khoản nằm ở Keycloak):**
1. Chưa có user Keycloak với email lead → tạo user Keycloak qua Admin
   API (mật khẩu ngẫu nhiên **12 ký tự chữ+số**, `temporary: false`,
   KHÔNG gắn required action nào; `emailVerified=false`; hồ sơ lead
   vào user attributes: phone/company/industry/brand/regions đa trị);
   tạo token kích hoạt (chỉ lưu SHA-256 hash trong bảng
   `account_activation_tokens` — BE 40c đổi `user_id` → `email` +
   `keycloak_sub` — hạn `ACTIVATION_LINK_TTL_DAYS` = 7 ngày, dùng 1
   lần); gửi email (fake log hiện tại, SES sau này) gồm mật khẩu tạm
   thời + link `{FRONTEND_ORIGINS[0]}/account/activate?token=<raw>`.
   Mật khẩu ngẫu nhiên đăng nhập được ngay cả khi chưa click link.
2. Đã có user → chỉ LINK (dùng chung `convert_lead`), KHÔNG gửi email
   mật khẩu, KHÔNG đổi mật khẩu của họ.
3. Pipeline lỗi (Keycloak down, gửi email lỗi...) không làm verify fail:
   lỗi được log, verify vẫn 200 (xem
   `app/accounts_service.py::run_account_pipeline`). Lưu ý: nếu email
   gửi thất bại, tài khoản + token đã lưu nhưng user chưa nhận được mật
   khẩu — gửi lại bằng `POST /v1/auth/resend-activation` (M4, xem dưới).

**Endpoint kích hoạt:**
- `GET /v1/auth/activate?token=...` → 200 `{email}` khi token hợp lệ;
  token lạ → 404 `ACTIVATION_TOKEN_NOT_FOUND`; đã dùng → 410
  `ACTIVATION_LINK_USED`; hết hạn → 410 `ACTIVATION_LINK_EXPIRED`.
- `POST /v1/auth/activate` `{token, new_password}` (mật khẩu mới tối
  thiểu 8 ký tự, ngắn hơn → 422) → đặt mật khẩu qua Keycloak Admin API
  (reset-password) + `emailVerified=true` + đánh dấu token đã dùng →
  200 `{activated:true, email}`. Token gắn với đúng 1 tài khoản (email
  + Keycloak sub) nên không kích hoạt hộ tài khoản khác được. Keycloak
  lỗi → 503 `KEYCLOAK_UNAVAILABLE` (token vẫn chưa dùng, thử lại được).
- Rate limit cả hai: 5/phút/IP (token là bí mật duy nhất trong request
  nên giới hạn theo IP — chống đoán token).

**Gửi lại / quên mật khẩu (M4, fix review lần 2 — 30/11/2026):**
- `POST /v1/auth/resend-activation` `{email}`: chỉ khi user Keycloak tồn
  tại VÀ `emailVerified=false` thì tạo mật khẩu ngẫu nhiên mới + token
  kích hoạt mới + gửi email (mật khẩu + link). Không tồn tại hoặc đã kích
  hoạt → vẫn 200 generic `{ok: true}`, không gửi gì (không lộ user có
  tồn tại không).
- `POST /v1/auth/forgot-password` `{email}`: chỉ khi user tồn tại thì
  tạo mật khẩu ngẫu nhiên mới + gửi email (đăng nhập ngay được; đổi lại
  sau qua link kích hoạt). Không tồn tại → vẫn 200 generic `{ok: true}`.
- Cả hai: rate limit 5/phút/email.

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
# BE 40c — Admin API (client dịch vụ awing-be, service account enabled):
KEYCLOAK_SERVICE_CLIENT_ID=awing-be
KEYCLOAK_SERVICE_CLIENT_SECRET=<secret của client awing-be trong Admin Console>
KEYCLOAK_ADMIN_URL=   # mặc định = KEYCLOAK_URL
LOGIN_RATE_LIMIT_PER_MINUTE=5
REGISTER_RATE_LIMIT_PER_MINUTE=5
ME_PATCH_RATE_LIMIT_PER_MINUTE=5
ACTIVATION_LINK_TTL_DAYS=7   # pipeline BE 40b: link kích hoạt hết hạn sau 7 ngày
# Redis BE (redis-be) — cache Keycloak/rate limit/Data API, 01/12/2026.
# Không đặt REDIS_URL → toàn bộ tính năng Redis TẮT lặng lẽ, BE chạy như
# cũ (dict trong bộ nhớ, không 503, không crash).
REDIS_URL=redis://localhost:6380/0   # host; trong compose: redis://redis-be:6379/0
KC_USER_CACHE_TTL_SECONDS=120        # TTL cache profile/roles user Keycloak
KC_DISCOVERY_CACHE_TTL_SECONDS=3600  # TTL cache discovery document Keycloak
```

Keycloak chạy trong Compose của FE repo (`docker-compose.yml`,
service `keycloak` + `keycloak-db`, realm import từ
`keycloak/realm-awing.json`). Client secret KHÔNG nằm trong repo —
lấy trong Admin Console (Clients → awing-web → Credentials) sau khi
import realm, rồi điền vào `.env` của BE. Client `awing-be` (dịch vụ)
cũng lấy secret ở Clients → awing-be → Credentials; client `awing-web`
phải bật `directAccessGrantsEnabled=true` để `POST /v1/auth/login`
(direct grant) chạy được — FE repo đang làm song song.

## BE 40c — Chuyển toàn bộ identity sang Keycloak (30/11/2026)

Quyết định tran chốt: Keycloak làm hết phần identity; BE không lưu user
nữa; khi cần thì BE gọi sang Keycloak (Admin API / userinfo). Mật khẩu
chuyển sang Keycloak. Phân quyền 3 lớp (Guest/Lead/Tài khoản) vẫn do BE
quản lý server-side như cũ — Keycloak chỉ gánh phía Tài khoản qua role.

**Thay đổi chính:**
- MỚI `app/keycloak_admin.py`: Admin API client — admin token bằng
  client-credentials (client dịch vụ `awing-be`, cache tới gần hết hạn),
  `get_user_by_email`, `create_user` (username=email, `temporary:false`,
  không required action), `set_password` (reset-password),
  `set_email_verified`, `delete_user`, `get_user`, `get_roles`;
  `httpx.Client(trust_env=False)` (quirk no_proxy IPv6). Keycloak chưa
  cấu hình hoặc gọi lỗi → 503 `KEYCLOAK_UNAVAILABLE`, không 500 mù.
- BỎ bảng `users` + `user_identities` (migration trong `app/db.py`):
  trước khi drop, archive toàn bộ user ra `exports/users-backup-<ngày-giờ>.json`
  (gitignored, quyền `0o600` — gồm email, Keycloak-sub-nếu-có, account_type, profile,
  hash argon2id giữ nguyên để sau này import sang Keycloak được vì
  Keycloak đọc được hash argon2) rồi mới DROP; backfill
  `leads.converted_keycloak_sub` từ OIDC sub trước khi drop. DB trống
  thì migration chạy thẳng. Cột `user_id` (INTEGER) bỏ khỏi mọi bảng key
  bằng email; `account_activation_tokens` dựng lại theo shape mới
  (`email` + `keycloak_sub` — token cũ bỏ vì chưa có link nào phát hành
  thật). MỚI bảng `deleted_accounts` (tombstone): token BE còn hạn hết
  hiệu lực ngay sau DELETE — kể cả ở `/v1/*` (BE 40c fix M1: `tiers.py`
  `resolve_identity` kiểm tra tombstone theo sub (account) / email
  (lead) rồi mới cho qua), và chặn tạo lại tài khoản bằng email đã
  xoá (xoá là cuối cùng; `post_lead`/`verify_lead` trả 403
  `EMAIL_DELETED` — fix M6).
- Tier resolution (`app/data_api/tiers.py`): chỉ tin claim trong BE JWT
  (`type=user`, sub = Keycloak sub, email, account_type) — không lookup
  DB/Keycloak. Token cũ không có claim `type` (Google R1) bị từ chối.
- `POST /v1/accounts`: tạo/link user qua Admin API (đã có → link, không
  tạo trùng; seed grants theo email như cũ).
- Pipeline (`leads.py` verify): sau OTP verify → tạo user Keycloak
  (mật khẩu ngẫu nhiên 12 ký tự, `temporary:false`, không required
  action) → ghi `converted_keycloak_sub`/`converted_at` → seed grants →
  CRM `account_created` → email mật khẩu + link kích hoạt (giữ nguyên
  mẫu email). Đã có user → chỉ link, không gửi email mật khẩu. Pipeline
  lỗi không làm verify fail. BE 40c fix (M2): pipeline chạy khi lead
  CHƯA convert, không phụ thuộc lần verify đầu hay verify lại —
  Keycloak chết đúng lần verify đầu thì lead verified-nhưng-chưa-convert,
  re-verify (OTP mới) chạy lại pipeline; CRM chỉ đẩy 1 lần.
- Activation: `POST /v1/auth/activate` → Admin API `set_password` +
  `set_email_verified(true)` → đánh dấu token đã dùng. Mã lỗi giữ
  nguyên (404/410 USED/410 EXPIRED). Mật khẩu vi phạm passwordPolicy
  của realm (Keycloak 400) → BE trả 400 `KEYCLOAK_VALIDATION`, không
  phải 503 (Minor 7).
- Gửi lại kích hoạt + quên mật khẩu (M4, mới sau review lần 2):
  `POST /v1/auth/resend-activation` `{email}` — chỉ khi user Keycloak
  tồn tại VÀ `emailVerified=false` thì tạo mật khẩu ngẫu nhiên mới +
  token kích hoạt mới + gửi email; không tồn tại hoặc đã kích hoạt rồi
  → vẫn 200 generic `{ok: true}` (không lộ user có tồn tại không).
  `POST /v1/auth/forgot-password` `{email}` — chỉ khi user tồn tại thì
  tạo mật khẩu ngẫu nhiên mới + gửi email chứa mật khẩu mới (đăng nhập
  ngay được; đổi lại sau qua link kích hoạt). Không tồn tại → 200
  generic. Cả hai giới hạn 5/phút/email, dùng chung helper sinh mật
  khẩu + gửi email với pipeline.
- Login (`POST /v1/auth/login`): direct grant sang Keycloak
  (`awing-web` + client secret) → userinfo (email + roles) → BE JWT 24h
  `{type:"user", sub:<keycloak-sub>, email, account_type}`. Rate limit
  5/phút/email+IP (M5 — key `login:<email>:<ip>`; trước đây chỉ theo
  email). `X-Forwarded-For` chỉ được tin khi peer trực tiếp nằm trong
  `TRUSTED_PROXY_CIDRS` (mặc định localhost + mạng Docker); BE chỉ được
  phép truy cập qua proxy Next.js ở production. Realm bật brute-force
  protection (`bruteForceProtected: true`, `failureFactor: 5`,
  `waitIncrementSeconds: 60`, `maxFailureWaitSeconds: 900`,
  `maxDeltaTimeSeconds: 43200`) + `passwordPolicy`
  `"length(8) and notUsername"`. Direct grant đã **deprecated ở OAuth
  2.1** — chọn vì giữ nguyên form đăng nhập của FE; phương án thay thế
  là redirect sang trang đăng nhập Keycloak (luồng OIDC đã có ở
  `GET /api/auth/keycloak`). OIDC callback KHÔNG chặn
  `email_verified is False` nữa (Minor 3 — thống nhất với login: user
  pipeline chưa click link kích hoạt vẫn đăng nhập được bằng mật khẩu
  ngẫu nhiên).
- Google: XOÁ luồng Google của BE (`app/routers/auth.py` đã xoá,
  route `/api/auth/google*` trả 404; `GOOGLE_CLIENT_ID/SECRET` ra khỏi
  config + `.env.example`). Login Google thật cần tạo OAuth client +
  điền env trên máy tran (chưa từng verify live; BE cũ cũng 503 khi
  chưa cấu hình nên không mất gì đang chạy). Keycloak brokering phía FE
  repo đang làm song song.
- `DELETE /v1/me` (thứ tự đã chọn sau review lần 2, fix M3 — BE trước,
  Keycloak sau): (1) ghi tombstone + ẩn danh hoá BE trong 1 transaction
  TRƯỚC — ẩn danh TẤT CẢ lead row theo email (không chỉ row đã convert),
  XOÁ hẳn `account_activation_tokens` theo email/sub, grants/views/
  history/docs XOÁ hẳn, consents/newsletter/event/job/contact ẩn danh;
  (2) rồi mới xoá user Keycloak qua Admin API. Xoá KC fail → 503 nhưng
  BE đã ẩn danh + tombstone đã có; user đăng nhập lại được (user KC
  còn) và retry DELETE được — token của user đã có tombstone vẫn vào
  được chính handler DELETE để dọn dẹp idempotent (`INSERT OR IGNORE`
  tombstone, CRM chỉ nhận 1 lần DELETE). Các endpoint `/v1/me/*` khác
  vẫn 401 khi có tombstone.
- Roles: BE đọc roles từ userinfo lúc login/callback → `account_type`
  (có role realm `customer` → customer, không thì prospect) → đưa vào
  BE JWT. `POST /v1/accounts` đọc roles qua Admin API (`get_roles`):
  lỗi thì fail-closed 503, KHÔNG mặc định "prospect" (Minor 2).
- `app/passwords.py` ĐÃ XOÁ + argon2-cffi ra khỏi requirements.txt —
  BE không hash mật khẩu nữa.
- Các fix nhỏ khác sau review lần 2: `get_user_by_email` chỉ nhận user
  có email khớp đúng (Minor 1); `GET /v1/me` khi Keycloak down trả
  `emailVerified: null` (không rõ) thay vì True sai từ lead (Minor 5);
  JWT user tiền-40c (loại R2-3, có `type=user`) vẫn được chấp nhận tới
  khi hết hạn 24h — cửa sổ tự hết hạn, không sửa code (Minor 6);
  `_lead_for_identity` không còn fallback "lead mới nhất cùng email"
  — tài khoản chỉ-OIDC không có lead thì mirror/view ghi `lead_id`
  null (Minor 8); cookie `state` OIDC đặt `Secure` khi request qua
  https (Minor 9); archive migration ghi `0o600` + stamp tới giây
  (Minor 11); `update_user_attributes` khoá theo user (in-process,
  1 worker — Minor 12); mật khẩu thô chỉ xuất hiện trong log fake
  email, provider thật không log body (Minor 14 — xem `app/email.py`
  `_send`); fake Keycloak kiểm tra client_id/secret ở direct grant +
  chỉ chấp nhận code OIDC test dùng, KHÔNG mô phỏng passwordPolicy
  (Minor 13 — xem `tests/fake_keycloak.py`).

**Đã kiểm chứng ở VM này (không có Docker — Keycloak thật chưa verify):**
- `pytest tests/` — 80 passed (62 cũ + 18 mới cho M1/M2/M3/M4/M5 và
  Minor 1/2/5/7/8/13; fake Keycloak bằng httpx MockTransport:
  `tests/fake_keycloak.py`). Ruff 0.17.6 cài được: `ruff check app/`
  còn 163 lỗi style có từ trước (B008 Depends, UP017 datetime.UTC,
  RUF100 noqa BLE001 thừa, F401, I001) — không do đợt fix này gây ra,
  chỉ 1 dòng mới (stamp archive) đã đổi sang `datetime.UTC` cho sạch.
- Live server trên DB scratch + fake Keycloak bằng stdlib HTTP server:
  full flow lead → OTP → verify → mock Keycloak có user mới → email kích
  hoạt → login bằng mật khẩu ngẫu nhiên TRƯỚC click → activate → login
  mật khẩu mới → `/v1/me` → PATCH → DELETE (25/25 check PASS) + OIDC
  callback live (307 về FE kèm `?auth_token=`, JWT decode đúng sub +
  email) + migration trên bản copy của `awing.db` thật (0 user → archive
  rỗng, 4 leads giữ nguyên, bảng users/user_identities đã drop).
  Sau fix review lần 2: live E2E chạy lại từ đầu (xem báo cáo fix).
- `grep -rn "FROM users\|users\." app/` chỉ còn 1 dòng trong
  migration/archive (`app/db.py`, SELECT để archive trước khi DROP).

**Hạn chế đã biết (ghi rõ, không giấu):**
- Vô hiệu hoá user trực tiếp trên Keycloak (disable, không qua DELETE
  `/v1/me`): BE JWT còn hạn vẫn dùng được cho tới khi hết hạn 24h, trừ
  `GET /v1/me` (đọc được trạng thái disable khi gọi được Keycloak thì
  trả 401 ngay). Muốn thu hồi ngay thì xoá qua `DELETE /v1/me`
  (tombstone chặn token ngay).
- `PATCH /v1/me` yêu cầu Keycloak sẵn sàng (503 khi KC down) — hồ sơ
  ghi ở Keycloak trước, rồi mới mirror sang lead/CRM.
- `GET /v1/me` khi Keycloak lag/down vẫn trả hồ sơ từ lead mirror
  (best-effort) — các trường chỉ có trên Keycloak (vd. tên đổi sau khi
  tạo) có thể cũ hơn cho tới khi KC đọc lại được; `emailVerified` lúc
  đó là `null` (không rõ), không phải True.
- User đã xoá đăng nhập lại được (user Keycloak còn) sau lần DELETE
  dở dang (KC xoá fail → 503): JWT mới chỉ dùng được để retry DELETE,
  mọi endpoint khác (`/v1/*`, `/v1/me/*`) đều 401 vì tombstone.

## Redis (redis-be) — cache Keycloak + denylist + rate limit + Data API cache (01/12/2026)

Service Redis RIÊNG cho BE (FE repo `docker-compose.yml`, service
`redis-be`, cổng `6380`, volume `redis-be-data`, `noeviction`,
mật khẩu bắt buộc `REDIS_BE_PASSWORD`). KHÔNG dùng chung Redis cache
của FE (cổng `6379`, `allkeys-lru` — được xoá key bất cứ lúc nào).
BE chạy trên host: `REDIS_URL=redis://localhost:6380/0` (có mật khẩu:
`redis://:<pass>@localhost:6380/0`); trong compose:
`redis://redis-be:6379/0`. Prefix key: `awing:be:`.

**Không đặt `REDIS_URL` → toàn bộ tính năng Redis TẮT lặng lẽ** — BE
chạy như trước 01/12/2026 (dict trong bộ nhớ, profile Keycloak gọi lại
mỗi lần, không có denylist chia sẻ), không 503, không crash. Đa worker
bắt buộc phải có Redis (dict fallback chỉ có tác dụng trên từng worker).

### Cái gì được cache (key — TTL — invalidate)

| Dữ liệu | Key | TTL | Invalidate |
|---|---|---|---|
| Profile user Keycloak (Admin rep) | `kcuser:<sub>` | `KC_USER_CACHE_TTL_SECONDS` = 120s | Sau `create_user` (nạp mới) / `set_password` / `set_email_verified` / `update_user_attributes` / `delete_user` |
| Roles realm của user | `kcrotes:<sub>` | cùng TTL profile | Cùng lúc với profile |
| Admin token (client-credentials) | `kc-admin-token` | token TTL − 60s biên | Hết hạn tự nhiên; `reset_token_cache()` xoá tay (test) |
| Discovery document realm | `kc-discovery` | `KC_DISCOVERY_CACHE_TTL_SECONDS` = 3600s | Hết hạn tự nhiên |
| Token đã thu hồi (denylist) | `revoked:<jti>` | thời gian còn lại của JWT | Hết hạn tự nhiên |
| Rate limit (sorted-set) | `rl:<key>` | = cửa sổ (60s) | Hết hạn tự nhiên |
| Data API cache | `data:<tier>:<endpoint>?<params>` | Guest 24h / Lead+Account 1h | ETL xong (`clear()`, SCAN theo prefix) |

- `GET /v1/me` đọc profile qua `keycloak_admin.get_user` (cache-aside)
  nên không gọi Keycloak mỗi lần; login (direct grant) và callback OIDC
  nạp profile vào cache ngay sau userinfo (write-through, best-effort —
  lỗi Admin API không làm hỏng đăng nhập).
- `GET /v1/me` khi Keycloak chết vẫn trả dữ liệu từ lead mirror
  (best-effort, như cũ); `emailVerified` lúc đó là `null` (không đoán).
- **Không cache:** mật khẩu (login luôn gọi token endpoint Keycloak),
  secret của client Keycloak, refresh token Keycloak (BE không dùng).

### Denylist + logout + `jti`

- Mọi BE JWT (user + lead) đều có `jti` (uuid4 hex) từ 01/12/2026.
  Token cũ không có `jti` thì check denylist bỏ qua (không revoke
  được — chấp nhận, hết hạn ≤ 24h).
- `POST /v1/auth/logout` (Bearer JWT hợp lệ) → ghi
  `revoked:<jti>` TTL = thời gian còn lại của JWT → 200. Token đã thu
  hồi gọi `/v1/me/*` hoặc `/v1/*` → 401 (check trong
  `tiers.resolve_identity`, sau khi decode JWT). `DELETE /v1/me` cũng
  thu hồi `jti` của token đang gọi.
- Tài khoản bị disable trên Keycloak: `/v1/*` trả 401 khi profile đã
  có trong cache (`enabled=false`); chưa có trong cache thì cho qua
  (fail-open — không gọi Keycloak chỉ để kiểm tra cờ này).

### Rate limit trên Redis

- Sorted-set theo key (`ZADD` timestamp, `ZREMRANGEBYSCORE` ngoài cửa
  sổ, `ZCARD` đếm, `EXPIRE` theo cửa sổ) — giữ nguyên key scheme
  (`email:`, `ip:`, `login:<email>:<ip>`) và ngữ nghĩa sliding-window.
  **Dùng wall-clock (`time.time()`) làm score** — `time.monotonic()`
  khác nhau giữa các process. Hai pipeline riêng (đếm rồi ghi) nên có
  race nhỏ: 2 request đồng thời đều thấy chưa đủ lượt thì cả hai đều
  qua (thừa tối đa 1 lượt) — chấp nhận được.
- Redis tắt/lỗi → fallback dict trong bộ nhớ như trước đây (chỉ có tác
  dụng trên worker đó) + log warning.

### Data API cache trên Redis

- Giữ nguyên interface `get/set/clear` của `app/data_api/cache.py`
  (router không đổi). Ghi dual-write (Redis + dict); đọc Redis trước,
  miss/lỗi thì đọc dict. `clear()` sau ETL xoá cả Redis (SCAN theo
  prefix `data:`, không dùng KEYS) lẫn dict.
- Key LUÔN gồm tier + endpoint + tham số — Khách không bao giờ nhận
  response đã cache của Lead. TTL giữ nguyên (Guest 24h / Lead 1h).
- Giới hạn đã biết: `clear()` lúc Redis chết chỉ xoá được dict; entry
  cũ trên Redis có thể sống tới hết TTL (tối đa 24h tầng Khách) — dữ
  liệu là số liệu tổng hợp công khai nên chấp nhận được.

### Fail-open (Redis chết/tắt)

- Mọi thao tác Redis qua helper `app/redis_client.py` bọc try/except →
  lỗi trả `None`/`False` + log warning (throttle 60s/log, tránh spam).
  BE không bao giờ 503 chỉ vì Redis chết: Keycloak gọi trực tiếp, rate
  limit về dict, Data API cache về dict, denylist bỏ qua (token đã
  logout có thể dùng tiếp tới hết hạn — chấp nhận, cùng mức rủi ro với
  thời gian trước khi có denylist).

### KHÔNG làm

- Dời session Keycloak/Infinispan sang Redis (đó là cấu hình cluster
  Keycloak, ngoài phạm vi BE). Session của Keycloak vẫn ở Infinispan
  của nó; BE chỉ giảm số lần gọi sang Keycloak.

## Live-verify trên máy tran (Keycloak thật — chưa verify ở VM này)

VM này không có Docker nên luồng Keycloak thật chưa chạy được ở đây
(code đã test bằng mock OIDC + fake Keycloak live, xem trên).

1. `docker compose up -d` ở FE repo; chờ `docker compose ps keycloak`
   healthy; kiểm tra `curl http://localhost:8080/realms/awing`
   trả JSON (realm đã import).
2. Kiểm tra realm có client `awing-be` (confidential, service account
   enabled) + role realm `account`/`customer` (FE repo làm song song —
   nếu chưa có thì tạo trong Admin Console: Clients → Create client
   `awing-be`, bật Client authentication + Service accounts; Realm roles
   → Create role `customer` nếu thiếu).
3. Lấy client secret: Keycloak Admin Console
   `http://localhost:8080/admin` → Clients → awing-web → Credentials
   → điền `KEYCLOAK_CLIENT_SECRET` vào `.env` của BE; Clients →
   awing-be → Credentials → điền `KEYCLOAK_SERVICE_CLIENT_SECRET`;
   kiểm tra Clients → awing-web → Settings →
   `directAccessGrantsEnabled=true`; restart backend.
4. Sao lưu DB trước khi chạy lần đầu: `cp awing.db awing.db.bak-40c`
   (migration BE 40c archive user ra `exports/users-backup-<ngày>.json`
   rồi DROP bảng users/user_identities — kiểm tra file archive có đủ
   user + hash argon2id trước khi tiếp tục).
5. Mở `GET /api/auth/keycloak` (hoặc bấm nút đăng nhập ở FE khi có)
   → phải redirect tới
   `http://localhost:8080/realms/awing/protocol/openid-connect/auth?...`
   (không phải 503).
6. Đăng nhập bằng user test tạo trong Admin Console (Users → Add user,
   đặt password ở tab Credentials) → phải về lại FE kèm `?auth_token=`,
   token decode ra `{type:"user", sub:<keycloak-sub UUID>, email, exp 24h}`.
7. Gọi `GET /v1/me` với token đó → 200, đúng email; gọi với lead token
   → 403; không token → 401.
8. Luồng lead→tài khoản: tạo lead → OTP (đọc từ log BE, `EMAIL_PROVIDER=fake`)
   → verify → kiểm tra user mới xuất hiện trong Admin Console
   (Users → tìm email, Credentials có password, Attributes có
   company/industry/regions, emailVerified=false) + email mật khẩu tạm
   thời + link kích hoạt (đọc từ log BE) → login bằng mật khẩu ngẫu
   nhiên TRƯỚC click → 200 → click link kích hoạt (hoặc gọi
   `POST /v1/auth/activate`) → login mật khẩu mới → 200 → `GET /v1/me`
   → 200 (`emailVerified=true`) → `POST /v1/accounts` với lead token
   → 201 + user JWT (lũy đẳng, `linked:true`) → `PATCH /api/leads/{id}`
   → 409 `LEAD_CONVERTED`.
9. Login trực tiếp: `POST /v1/auth/login` với email+mật khẩu của user
   pipeline → 200 + BE JWT; sai mật khẩu → 401 `INVALID_CREDENTIALS`.
10. `DELETE /v1/me` với token đó → 200 → user biến mất khỏi Admin
    Console, token cũ gọi `GET /v1/me` → 401.
