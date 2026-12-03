"""Data API package (R2-1, BE 27-38).

- policy.py: ma trận mở khoá + giới hạn tầng — nay ở app/permissions/policy.py.
- labels.py: nhãn hiển thị + lookup — nay ở app/repositories/labels.py +
  app/repositories/provinces.py (seed ở app/services/seed.py).
- Xác thực tầng từ token ở server: nay ở app/dependencies/auth.py
  (``resolve_identity``); kiểm tra quyền ở app/permissions/data.py.
- cache.py: cache trên Redis (backend chính từ 01/12/2026).
- hexes.py: H3 res 7/8 + gộp ngưỡng.
- queries.py: tầng truy vấn dữ liệu (snapshot/timeseries/breakdown/hexes/meta).
- ETL: ngoài BE (pipeline/DWH); BE chỉ đọc fact/MV.
- exports.py: job xuất file + link tải có chữ ký.
- router.py: HTTP shell /v1/*.
"""
