# Transport Points — điểm giao thông từ OpenStreetMap (ODbL)

Layer "Giao thông": sân bay, cảng, ga tàu hỏa, ga metro, bến xe/trạm
dừng nghỉ trên bản đồ, tách khỏi layer văn hóa. Nguồn dữ liệu cộng
đồng OpenStreetMap qua Overpass API (không cần key), KHÔNG phải
nguồn chính thức. Mirror kiến trúc Culture Points
(`docs/culture-points-wikidata.md`): sync worker + bảng riêng +
endpoint chỉ đọc.

## Licence (ODbL) — đọc trước khi deploy

OpenStreetMap dùng licence **ODbL 1.0**: dùng mọi mục đích kể cả
thương mại, không phí, với 2 nghĩa vụ:

1. **Attribution** "© OpenStreetMap contributors" hiển thị rõ — mọi
   response của endpoint đều mang `attribution` này, FE phải hiển
   thị kèm layer; mỗi bản ghi có `source_url` về element OSM.
2. **Share-alike cho derivative database** dùng công khai: bảng
   `transport_points` trích từ OSM phục vụ qua API công khai là
   derivative database, phải sẵn sàng cung cấp bảng đó dưới ODbL
   khi được yêu cầu. Bảng này **chỉ chứa dữ liệu OSM** (không trộn
   nguồn khác) để phạm vi share-alike gọn đúng bảng đó, không lan
   sang dữ liệu ACM/văn hóa. Hiển thị marker là produced work (chỉ
   cần attribution).

Overpass public instance theo fair-use (<10.000 query/ngày,
<1–5 GB/ngày): sync 5 query nhỏ/tuần (1 query/loại, tổng vài trăm
KB) nằm sâu trong giới hạn. Mirror dự phòng (kumi.systems,
nchc.org.tw) phục vụ cùng dữ liệu OSM nên licence/attribution
không đổi khi fallback.

## Pipeline

```
Overpass API (overpass-api.de + mirror kumi.systems/nchc.org.tw,
5 query nhỏ theo loại/tuần, không key)
  -> TransportSyncWorker (xem §Sync)
  -> bảng transport_points (+ transport_sync_runs)
  -> GET /v1/transport-points (chỉ đọc, mở cho guest như views)
```

## 5 loại (slug + priority chung BE+FE)

Priority là DATA một nơi: `TRANSPORT_PRIORITY` trong
`app/services/transport_sync.py`; endpoint trả cột `priority` đã lưu.

| slug | Tên | Priority | Tag OSM | Đếm thô live 2026-12-12* |
|---|---|---|---|---|
| `airport` | Sân bay | 5 | `aeroway=aerodrome` | 42 |
| `port` | Cảng | 4 | `industrial=port` \| `landuse=harbour` \| `harbour=yes` | 127 |
| `railway_station` | Ga tàu hỏa | 3 | `railway=station` (trừ ga metro) | 293† |
| `metro_station` | Ga metro | 2 | `station=subway` | 82 |
| `bus_rest` | Bến xe/Trạm dừng nghỉ | 1 | `amenity=bus_station` \| `highway=rest_area` \| `highway=services` | 791 |

\* Khảo sát 1 query gộp `out center tags` trong area
`ISO3166-1=VN` 2026-12-12: tổng 1.335 element (880 node, 446 way,
9 relation). Sync thật tách 5 query theo loại (xem §Sync) với
cùng selector, tổng element kỳ vọng tương đương.
Số sau lọc/dedupe/map tỉnh xem `detail` của lần chạy đầu trong
`transport_sync_runs` (hoặc `GET /v1/admin/sync/status`).
† `railway=station` thô 371, trong đó 78 element cũng là
`station=subway` nên phân loại metro (đặc thù trước) — 1 element
chỉ 1 dòng, không nhân bản. Thứ tự phân loại đa tag:
airport > metro > railway > port > bus_rest.

### Quy tắc lọc (tag OSM kiểm chứng được, không bịa tiêu chí)

- Mọi loại: loại element mang tag trạng thái
  `construction`/`proposed`/`disused`/`abandoned`/`demolished`/
  `razed`/`closed` (giá trị khác `no`/`false`) — vd sân bay Long
  Thành (`construction=yes`, cả way lẫn relation), Nà Sản
  (`abandoned=yes`). Tag tiền tố kiểu `construction:station=subway`
  không loại: element vẫn có tag chính (ga Giáp Bát là ga tàu thật,
  phần metro đang xây).
- Sân bay dân dụng: thêm loại `military=*` (vd `military=airfield`,
  11 element live), `usage=military`, `operator:type=military`,
  `access=private|no|military`, `aerodrome:type` mà mọi token đều
  thuộc {`military`, `private`}. `aerodrome:type=military/public`
  (Cam Ranh, lưỡng dụng có dân dụng) được **giữ**. Giới hạn dữ liệu:
  sân bay quân sự không mang tag nào trên (vd Gia Lâm) vẫn lọt; ga
  metro quy hoạch/đang xây không mang tag trạng thái (phần lớn 82 ga
  metro ngoài Hà Nội/TP.HCM tuyến đang vận hành) cũng vẫn lọt —
  OSM không có cờ trạng thái tin cậy cho các trường hợp này, không
  tự thêm danh sách tên cứng.
- Chỉ tọa độ trong khung VN lat 8–24, lng 102–110 (như culture);
  ngoài khung loại bỏ — vd sân bay + âu tàu Trường Sa (lng 111.92).
- Tên: `name:vi` ưu tiên, rồi `name`. Thiếu tên: airport/port/
  railway/metro bị loại; riêng `bus_rest` **giữ** với nhãn loại hình
  generic "Bến xe"/"Trạm dừng nghỉ" (không bịa tên riêng) vì đa số
  trạm nghỉ OSM không có tên (live: rest_area 113/172, services
  38/88, bus_station 117/531 thiếu tên). Số loại/giữ không tên nằm
  trong `detail` mỗi lần chạy.
- Dedupe: cùng type + tên chuẩn hóa (gập dấu) + tọa độ gần (bán
  kính theo loại: airport 2.000m, port 1.000m, rail/metro 500m,
  bus_rest 300m) = 1 địa điểm (node ga + polygon nhà ga, cảng
  `industrial` + `harbour` chồng nhau). Giữ element nhiều tag hơn,
  rồi way/relation hơn node. Cùng tên xa nhau (2 tuyến metro trùng
  tên ga) vẫn 2 dòng.

## Map tỉnh (point-in-polygon)

OSM không có đơn vị hành chính sẵn: sync gán tỉnh bằng
point-in-polygon với seed **`scripts/data/vietnam-provinces.json`**
(131.150 byte, copy nguyên từ FE `public/data/vietnam-provinces.json`
— 63 polygon tỉnh cũ, `properties.province` đã map 34 tỉnh 2025,
nguồn GADM 4.1 theo comment FE `RadarMap.tsx`; cùng 1 nguồn ranh
giới với choropleth FE). Parse Polygon/MultiPolygon + holes bằng
stdlib, bbox prefilter. File chỉ dùng phía server để gán tên tỉnh,
không phục vụ qua API (lưu ý licence GADM khi phân phối lại repo).

- Không khớp polygon nào (điểm ngoài biển, đảo không có polygon,
  biên) → `province` NULL, vẫn hiển thị toàn quốc, không gán nhầm;
  số lượng ở `unmapped_province` của lần chạy.
- `province_code` (mã ACM) resolve best-effort như culture (NULL khi
  ACM chưa sync — endpoint lọc fallback theo tên tỉnh).
- Seed hỏng/thiếu file: sync vẫn ghi dữ liệu, `province` NULL toàn
  bộ, status `partial` để lộ rõ suy giảm.

## Endpoint

```
GET /v1/transport-points?type=airport&province=100001&region=Bac
```

- Query params: `type` (1 trong 5 slug; bỏ trống = tất cả),
  `province` (mã tỉnh ACM **hoặc** tên tỉnh app/alias — khác
  culture-points chỉ nhận mã khi ACM đã sync), `region`
  (Bac|Trung|Nam).
- Tier: mở cho **guest** như views; rate limit + cache /v1 như
  culture-points.
- Response (sắp xếp `priority` giảm dần):
  ```json
  {
    "asOf": "2026-12-12",
    "total": 1,
    "points": [
      {"source_id": "osm:relation/20136775", "type": "airport",
       "name": "Sân bay Quốc tế Nội Bài", "province": "Ha Noi",
       "province_code": "100001", "priority": 5,
       "lat": 21.214, "lng": 105.802,
       "source_url": "https://www.openstreetmap.org/relation/20136775"}
    ],
    "attribution": "© OpenStreetMap contributors"
  }
  ```
- `source_id` dạng `osm:node/<id>` | `osm:way/<id>` |
  `osm:relation/<id>`; `province`/`province_code` nullable.
- Dòng `province` NULL chỉ hiện khi không lọc tỉnh/miền.
- Chưa sync lần nào → 503 `DATA_NOT_READY`; lọc ra 0 dòng → 200 +
  `total: 0`. Lỗi param: 400 `INVALID_REGION` / `INVALID_PROVINCE` /
  `INVALID_TRANSPORT_TYPE`.
- Trả tọa độ thô như culture-points: sân bay/cảng/ga là địa điểm
  công khai, tọa độ vốn công khai trên OSM.

## Sync

Worker `TransportSyncWorker` trong pod BE (mirror
`CultureSyncWorker`, không CLI):

- Chu kỳ **1 lần/tuần** (`TRANSPORT_SYNC_INTERVAL_SECONDS`, mặc định
  604800s). Lần đầu trễ 900s sau boot
  (`TRANSPORT_SYNC_FIRST_RUN_DELAY_SECONDS`, lệch pha culture 600s)
  và bỏ qua nếu lần chạy `ok` gần nhất còn tươi; tắt riêng bằng
  `TRANSPORT_SYNC_ENABLED=false` (vẫn trigger tay được).
- Trigger tay / trạng thái qua API admin (header `X-MCP-Admin-Key`):
  - `GET /v1/admin/sync/status` — có thêm khối `transport`.
  - `GET /v1/admin/sync/runs?sync=transport&limit=20`.
  - `POST /v1/admin/sync/transport/run` — 202 ngay, chạy nền; 409
    khi worker đang chạy; rate limit như culture.
- Mỗi lần chạy: advisory lock riêng (key 20261212) → **5 query
  nhỏ theo loại** (airport → port → railway_station →
  metro_station → bus_rest; timeout 240s client/180s server mỗi
  query) → gộp element (ga metro chồng ở query railway + metro,
  dedupe theo kind/id) → parse/lọc/dedupe/map tỉnh → upsert + xóa
  stale **chỉ cho loại fetch thành công và còn dòng sau lọc**,
  trong 1 transaction → ghi `transport_sync_runs` (`detail` JSON:
  per_type + mọi số loại/dedupe/unmapped + `fetch` ghi endpoint
  thành công/số element hoặc lỗi của từng loại) → nhả lock, xoá
  cache /v1.
- **Mirror dự phòng** (2026-12-14): máy chính `overpass-api.de`
  trả 502 cả 3 lần retry ở 2 lần trigger 12/12 + 14/12 (lần 14/12
  hỏng <1s — dấu hiệu gateway/instance hỏng, không phải query
  nặng: query gộp cũ chỉ ~1.335 element/vài trăm KB, query quá
  nặng sẽ 504/timeout sau thời gian dài chứ không 502 tức thì).
  Mỗi query theo loại thử lần lượt `TRANSPORT_OVERPASS_ENDPOINTS`
  (mặc định `overpass-api.de` → `overpass.kumi.systems` →
  `overpass.nchc.org.tw`, phân tách dấu phẩy; env rỗng về mặc
  định). Cùng dữ liệu OSM/ODbL ở mọi endpoint, attribution không
  đổi. Mỗi endpoint tối đa 3 lần thử (1 + retry 2), backoff 5s/10s,
  504 chờ nền 30s/60s như cũ.
- **429**: không chờ tại chỗ — chuyển endpoint kế tiếp ngay và
  cooldown endpoint bị 429 tới hết `Retry-After` cho các loại sau
  trong cùng lượt (`Retry-After` là giới hạn của từng instance,
  mirror là máy khác nên không vi phạm; không gọi lại endpoint đó
  trước khi hết cooldown). Mọi endpoint cùng cooldown thì chờ tới
  `Retry-After` sớm nhất rồi thử lại 1 lượt. Endpoint hỏng hết
  retry bị đánh dấu down trong lượt: loại sau thử endpoint còn
  khỏe trước, chỉ quay lại endpoint down khi mọi endpoint khỏe
  đều hỏng — máy chính chết không làm mỗi loại tốn thêm 3 lần thử.
- Loại nào hỏng mọi endpoint / trả 0 element / 0 dòng sau lọc →
  **giữ nguyên dữ liệu cũ của loại đó** (không prune), các loại
  khác vẫn ghi, status `partial`; hỏng cả 5 loại → giữ nguyên
  toàn bộ, status `failed`; seed polygon hỏng → `partial`; lock
  đang giữ → `skipped`.
- HTTP client dùng lại của culture (`trust_env=False` + proxy/SSL
  env tường minh — quirk `no_proxy` IPv6 của VM), client mới cho
  mỗi loại như culture (proxy chết lặng keep-alive).

## Schema

`db/awing_schema.sql` (áp tự động lúc boot, idempotent):

- `transport_points(source_id, type, name, province, province_code,
  priority, lat, lng, source_url, license='ODbL',
  attribution='© OpenStreetMap contributors', retrieved_at,
  synced_at)` — PK `(source_id, type)`; index `(type)`,
  `(province_code)`, `(province)`, `(priority)`.
- `transport_sync_runs(id, started_at, finished_at, status,
  groups_fetched, rows_written, unmapped_province, detail, error)`
  — mirror `culture_sync_runs`; `groups_fetched` = số loại
  (0–5) fetch thành công, còn dòng sau lọc và đã ghi.

## Deploy

1. Pull code + restart BE (schema tự áp lúc boot; env mới có mặc
   định đúng, configmap đã kèm 3 biến `TRANSPORT_SYNC_*` +
   `TRANSPORT_OVERPASS_ENDPOINTS`).
2. Trigger sync đầu tiên: `POST /v1/admin/sync/transport/run`
   (header `X-MCP-Admin-Key`), poll `GET /v1/admin/sync/status`
   tới khi `transport.last_run.status=ok`.
3. Kiểm tra `GET /v1/transport-points?type=airport` có dữ liệu +
   attribution; FE hiển thị attribution OSM kèm layer.
