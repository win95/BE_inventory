"""Data API package (R2-1, BE 27-38).

- policy.py: ma trận mở khoá + giới hạn tầng (MỘT chỗ duy nhất).
- labels.py: nhãn hiển thị + lookup dạng dữ liệu (data_labels, aliases).
- tiers.py: xác thực tầng từ token ở server.
- cache.py: cache trong tiến trình (Redis là điểm thay sau).
- hexes.py: H3 res 7/8 + gộp ngưỡng.
- queries.py: tầng truy vấn dữ liệu (snapshot/timeseries/breakdown/hexes/meta).
- ETL: ngoài BE (pipeline/DWH); BE chỉ đọc fact/MV.
- exports.py: job xuất file + link tải có chữ ký.
- router.py: HTTP shell /v1/*.
"""
