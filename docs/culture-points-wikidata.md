# Culture Points — điểm văn hóa từ Wikidata (CC0)

Layer "Culture Points": điểm văn hóa công khai trên bản đồ (di tích,
bảo tàng, làng nghề, lễ hội, địa điểm văn hóa cộng đồng). Nguồn dữ liệu
cộng đồng Wikidata (CC0, không cần key, không cần tài khoản), KHÔNG
phải nguồn chính thức — mọi response đều ghi attribution
`"Wikidata, CC0"` và mỗi bản ghi có `source_url` về trang Wikidata
của nó.

## Pipeline

```
Wikidata SPARQL (query.wikidata.org/sparql, không key)
  -> CultureSyncWorker (1 lần/tuần, xem §Sync)
  -> bảng culture_points (+ culture_sync_runs)
  -> GET /v1/culture-points (chỉ đọc, mở cho guest như views)
```

## 5 nhóm (slug chung BE+FE)

| slug | Tên | Định nghĩa truy vấn (P17 = Q881 Việt Nam, CÓ P625) | Live 2026-12-09 |
|---|---|---|---|
| `heritage` | Di tích/Di sản | P757 (mã UNESCO) HOẶC P31/P279* ∈ {Q9259 World Heritage Site, Q839954 archaeological site, Q1081138 historic site, Q4989906 monument} | **81** |
| `museum` | Bảo tàng/Không gian nghệ thuật | P31/P279* Q33506 museum | **53** |
| `craft_village` | Làng nghề | nhãn tiếng Việt chứa "làng nghề" | **0** |
| `festival` | Lễ hội | P31/P279* Q132241 festival | **1** |
| `community` | Địa điểm văn hóa cộng đồng | P31/P279* ∈ {Q4161959 Vietnamese communal house (đình làng), Q5061188 house of culture (nhà văn hóa), Q1329623 cultural center} | **19** |

Tổng sau sync lần đầu (2026-12-09): **154 dòng** (155 lượt nhóm —
Q10743440 Bến Nhà Rồng thuộc cả `museum` lẫn `heritage`, nên PK bảng
là `(qid, type)` chứ không phải `qid` đơn).

### Vì sao heritage = 81 chứ không phải 8 (số di sản UNESCO của VN)

P31=Q9259 trực tiếp chỉ có **1** bản ghi ở VN (Quần thể Di tích Cố đô
Huế) — phần lớn di sản UNESCO được ghi bằng các class khác hoặc chỉ
mang property P757 (mã UNESCO). Đếm live 2026-12-09: P757 có 22 item,
20 có tọa độ (18 QID riêng sau dedupe — Q10810559 Tràng An, Q23513
Phong Nha–Kẻ Bàng, Q190128 Vịnh Hạ Long mỗi item có 2 P625 hơi khác
nhau). Cộng thêm archaeological site (22), historic site (10),
monument (55), hợp nhất dedupe theo QID = 82; trừ 1 tọa độ ngoài VN
(Q96413999 Vietnam Veterans Memorial, Point(-122.9 47.03) — P17=Q881
nhưng tọa độ ở bang Washington, Mỹ; bị loại bởi luật khung VN) = **81**.

### Vì sao craft_village = 0 và festival = 1 (không phải lỗi sync)

- Làng nghề: Wikidata không có class P31 nào cho "làng nghề" — 4 item
  biết tới (Q10787430 Làng nghề Việt Nam, Q24958425 Lật Dương,
  Q10787429 Sơn Đồng, Q10787428 Chuôn Ngọ) đều không có P31, và
  **không item nào có tọa độ P625** nên không vẽ được lên bản đồ.
- Lễ hội: 25 lễ hội ở VN, chỉ **1** có tọa độ (Q109116323 Lễ hội Văn
  Hóa Dân Gian Việt Bắc) — luật "chỉ lấy bản ghi có P625" loại 24 còn
  lại. Muốn nhiều lễ hội hơn cần nguồn khác (không bịa tọa độ).

### Quy tắc lấy bản ghi (áp cho cả 5 nhóm)

- Chỉ lấy tọa độ hợp lệ: trong khung VN lat 8–24, lng 102–110,
  không 0,0. Ngoài khung = dữ liệu sai, loại bỏ.
- Dedupe theo QID, lấy dòng đầu tiên (câu SPARQL `ORDER BY ?item
  ?coord ?admin` nên "đầu" là ổn định giữa các lần chạy — 1 QID có
  thể có 2–3 P625 hơi khác nhau, vd Q1048345 Bảo tàng Dân tộc học
  Việt Nam, Q3654706).
- Tên: label tiếng Việt ưu tiên, fallback tiếng Anh (label service
  `wikibase:language "vi,en"`); mô tả ngắn nếu có (`?itemDescription`).

## Map tỉnh (DATA, không hardcode)

P131 (đơn vị hành chính của Wikidata) thường là xã/phường/quận/huyện
chứ không phải tỉnh — vd Q10831060 Tây Mỗ, Q1926820 Quận 3. Ánh xạ
P131 → tỉnh app nằm ở **`scripts/data/wikidata_admin_units.csv`**
(74 QID gặp ở lần sync đầu, 71 map được, 3 không: Q1223 Washington,
Q42735 Olympia — thuộc bản ghi tọa độ Mỹ đã loại; Q2289221 Nam Bộ —
là miền, không phải tỉnh). File này build bằng cách đi ngược chuỗi
P131 tới khi gặp tên tỉnh trong `scripts/data/provinces.csv` /
`scripts/data/province_aliases.csv` (chuỗi đi được ghi ở cột `chain`).
Sync chỉ tra cứu file này.

- Không map được (thiếu P131 — 29/154 dòng ở lần đầu — hoặc QID chưa
  có trong CSV) → `province` NULL, vẫn hiển thị toàn quốc, **không
  gán nhầm tỉnh khác**. Số lượng báo trong summary sync
  (`unmapped_province`) và dòng `culture_sync_runs`.
- `province_code` (mã ACM, vd "100079") resolve thêm lúc sync từ
  `acm_province_daily` (best-effort: NULL khi ACM chưa sync).
  Endpoint lọc miền bằng hợp của mã ACM và tên tỉnh app của miền
  (bảng `provinces`) nên ACM sync 1 phần cũng không sót tỉnh; lọc
  tỉnh lẻ khớp theo mã hoặc tên tỉnh app.
- Khi Wikidata xuất hiện P131 mới: lần sync sau đếm nó vào
  `admin_unmapped`; bổ sung 1 dòng vào CSV rồi sync lại.

## Endpoint

```
GET /v1/culture-points?region=Bac&province=100079&culture_type=museum
```

- Query params: `region` (Bac|Trung|Nam), `province` (mã tỉnh ACM,
  vd "100079" — FE gửi mã như các endpoint /v1 khác),
  `culture_type` (1 trong 5 slug; bỏ trống = tất cả).
- Tier: mở cho **guest** như views (không check quyền).
- Response:
  ```json
  {
    "asOf": "2026-12-09",
    "total": 53,
    "points": [
      {"qid": "Q1048345", "name": "Bảo tàng Dân tộc học Việt Nam",
       "type": "museum", "province_code": "100001",
       "lat": 21.040556, "lng": 105.798333,
       "admin_unit": "Hà Nội",
       "source_url": "https://www.wikidata.org/wiki/Q1048345",
       "sitelinks": 12, "unesco": false, "priority_tier": "medium"}
    ],
    "attribution": "Wikidata, CC0"
  }
  ```
- `asOf` = ngày lấy dữ liệu mới nhất (`MAX(retrieved_at)`).
- Ưu tiên hiển thị (2026-12-12, cho kích thước marker FE): mỗi point
  thêm `sitelinks` (int, `wikibase:sitelinks` — số bài Wikipedia,
  proxy độ nổi tiếng), `unesco` (bool, có P757) và `priority_tier`
  (`large`|`medium`|`small`): large khi UNESCO hoặc sitelinks ≥
  `CULTURE_PRIORITY_SITELINKS_LARGE` (mặc định 20), medium khi
  sitelinks ≥ `CULTURE_PRIORITY_SITELINKS_MEDIUM` (mặc định 5), còn
  lại small. Ngưỡng chốt theo phân bố thật WDQS 2026-12-12 (1 query
  gộp 4 nhóm có tọa độ, 153 item trong khung VN, UNESCO 20,
  sitelinks trung vị 2, p75=5, p90=15, max 127): large 24 (~16%),
  medium 31, small 98. Dòng sync trước 2026-12-12 có
  sitelinks=0/unesco=false (tier small, trừ khi UNESCO) cho tới lần
  sync kế tiếp ghi đè.
- `province_code` null khi chưa map được tỉnh / ACM chưa sync.
- `note` chỉ xuất hiện khi cần — hiện tại: `culture_type=craft_village`
  trả rỗng kèm note giải thích vì sao không có điểm nào.
- Chưa sync lần nào → 503 `DATA_NOT_READY` (như các endpoint /v1
  khác); lọc ra 0 dòng → 200 + `total: 0`.
- Lỗi param: 400 `INVALID_REGION` / `INVALID_PROVINCE` /
  `INVALID_CULTURE_TYPE`.

### Vì sao endpoint này TRẢ tọa độ thô (khác hexes)

Quy tắc "không trả tọa độ thô" của /v1 áp cho dữ liệu địa điểm kinh
doanh tổng hợp (hexes: ô H3 res 7/8 che tọa độ từng venue). Culture
Points là địa điểm **công khai** — di tích, bảo tàng, đình làng —
tọa độ của chúng vốn công khai trên Wikidata, trả thẳng là đúng bản
chất dữ liệu, không lộ thông tin riêng tư nào.

## Sync

Worker `CultureSyncWorker` chạy trong pod BE (mirror `AcmSyncWorker`,
không còn CLI — đã xóa `app/sync_culture.py`, thiết kế lại không script
2026-12-10):

- Chu kỳ: **1 lần/tuần** (`CULTURE_SYNC_INTERVAL_SECONDS`, mặc định
  604800s). Lần đầu trễ 600s sau boot (`CULTURE_SYNC_FIRST_RUN_DELAY_SECONDS`)
  và bỏ qua nếu lần chạy `ok` gần nhất còn tươi; tắt riêng bằng
  `CULTURE_SYNC_ENABLED=false` (vẫn trigger được tay qua API).
- Trigger tay / xem trạng thái qua API admin (header `X-MCP-Admin-Key`,
  như `/v1/admin/mcp-keys`):
  - `GET /v1/admin/sync/status` — lần chạy mới nhất từng sync + worker
    đang chạy hay không + lần chạy kế tiếp ước tính.
  - `GET /v1/admin/sync/runs?sync=culture&limit=20` — lịch sử chạy.
  - `POST /v1/admin/sync/culture/run` — trả 202 ngay, chạy nền (1 lần
    chạy mất 5–10 phút); 409 khi worker đang chạy.
- Mỗi lần chạy: advisory lock (key 20261209) → fetch từng nhóm qua
  SPARQL (timeout 180s/nhóm, retry 2 lần) → upsert từng nhóm trong 1
  transaction riêng → xóa dòng cũ của nhóm đã fetch OK mà lần này
  không còn → ghi 1 dòng `culture_sync_runs` → nhả lock, xoá cache /v1.
- Nhóm nào fetch/upsert hỏng thì giữ nguyên dòng cũ, status
  `partial`; không nhóm nào xong → `failed`; lock đang giữ → `skipped`.
- Kết quả đếm live (truy vấn SPARQL trực tiếp, 2026-12-09):
  `heritage: 81, museum: 53, craft_village: 0, festival: 1,
  community: 19` = 154 dòng, `unmapped_province=29` (đều do thiếu
  P131). Sync qua service đã chạy xong nhóm `heritage` end-to-end
  (81 dòng vào DB, 2 lần); full 5 nhóm qua service CHƯA chạy xong 1
  lần nào — 2 lần thử đều kẹt ở nhóm thứ 2 do lỗi keep-alive (xem
  §Lưu ý HTTP), đã sửa bằng client mới mỗi nhóm và kiểm chứng live
  heritage+museum nối tiếp OK (16s). Trước khi push, coordinator
  chạy lại `CULTURE_LIVE=1 pytest tests/test_culture_points_live.py`
  để xác nhận full sync `status=ok` với đúng các con số trên.

### Lưu ý HTTP (VM)

VM có `no_proxy` chứa IPv6 bracket làm httpx lỗi `InvalidURL` khi
đọc env, và egress proxy MITM-TLS nên client sync dùng
`trust_env=False` + proxy tường minh từ `HTTPS_PROXY` + verify theo
`SSL_CERT_FILE` (xem `culture_sync._http_client`). Trên máy tran
(không có proxy env) thì đi trực tiếp, verify mặc định.

Keep-alive: KHÔNG tái dùng 1 httpx.Client cho cả 5 nhóm — egress
proxy giữ keep-alive rồi "chết lặng" connection sau request đầu,
request thứ 2 tái dùng connection cũ thì treo tới read timeout
(heritage luôn xong, museum treo 3 lần × 180s trong 2 lần sync
2026-12-09; gọi lẻ bằng connection mới thì museum về 200 trong
3.4s). Sync tạo client mới cho mỗi nhóm; kiểm chứng live sau sửa:
heritage 125 rows (13.6s) rồi museum 61 rows (2.3s) nối tiếp OK.

## Schema

`db/awing_schema.sql` (áp tự động lúc boot qua `app/migrate.py`,
như mọi bảng khác):

- `culture_points(qid, type, name, province, province_code, lat, lng,
  admin_unit, description, source_url, license='CC0',
  attribution='Wikidata, CC0', sitelinks, unesco, retrieved_at,
  synced_at)` —
  PK `(qid, type)`; index `(type)`, `(province_code)`, `(province)`.
- `culture_sync_runs(id, started_at, finished_at, status,
  groups_fetched, rows_written, unmapped_province, detail, error)` —
  `detail` là JSON `per_type`.
