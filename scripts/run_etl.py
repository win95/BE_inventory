"""ETL đã chuyển ra ngoài BE — pipeline/DWH ghi fact/MV, BE chỉ SELECT.

Smoke Data API sau khi DB đã có dữ liệu:
    curl localhost:8000/v1/meta
    curl localhost:8000/v1/snapshot
"""

import sys

print(__doc__.strip(), file=sys.stderr)
raise SystemExit(2)