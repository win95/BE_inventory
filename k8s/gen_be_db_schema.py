#!/usr/bin/env python3
"""Regenerate k8s/be-db-schema.yaml từ db/awing_schema.sql.

Chạy từ repo root:
    python3 k8s/gen_be_db_schema.py
Sau đó render lại bundle:
    python3 k8s/render.py        # k8s/all-prod.yaml / all-staging.yaml

Logic (giữ từ script cũ trong /tmp của VM làm việc — script đó đã mất,
viết lại và lưu vào repo để lần sau không phụ thuộc /tmp): đọc
db/awing_schema.sql rồi nhúng nguyên văn vào block scalar dưới key
01-awing_schema.sql. Không sửa tay file GENERATED.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "db" / "awing_schema.sql"
OUT = ROOT / "k8s" / "be-db-schema.yaml"

HEADER = """# ConfigMap schema Postgres BE — GENERATED, KHÔNG sửa tay.
#
# Nguồn: db/awing_schema.sql ({size} bytes, {lines} dòng) — regenerate bằng:
#   python3 k8s/gen_be_db_schema.py
# (logic: đọc db/awing_schema.sql rồi nhúng nguyên văn vào block scalar
# dưới đây, key 01-awing_schema.sql).
#
# Mount vào /docker-entrypoint-initdb.d/01-awing_schema.sql của StatefulSet
# be-db (k8s/be-db.yaml) — giống compose mount
# ./db/awing_schema.sql:/docker-entrypoint-initdb.d/01-awing_schema.sql:ro.
# Script init chỉ chạy lần đầu khi PVC còn trống; đổi schema sau đó phải
# chạy tay bằng psql (xem k8s/be-db.yaml).
#
# ĐÃ KIỂM TRA đầu file: chỉ có CREATE SCHEMA IF NOT EXISTS awing + SET
# search_path, KHÔNG có CREATE DATABASE/ROLE/USER — initdb.d chạy dưới
# quyền POSTGRES_USER (awing) trên POSTGRES_DB (awing) nên chạy sạch.
apiVersion: v1
kind: ConfigMap
metadata:
  name: be-db-schema
  namespace: pmo
  labels:
    app: be-db
data:
  01-awing_schema.sql: |
"""


def main() -> None:
    sql = SCHEMA.read_text(encoding="utf-8")
    size = len(sql.encode("utf-8"))
    lines = sql.count("\n")
    header = HEADER.format(size=size, lines=lines)
    body = "".join(f"    {line}\n" for line in sql.splitlines())
    OUT.write_text(header + body, encoding="utf-8")
    print(f"wrote {OUT} ({size} bytes, {lines} lines)")


if __name__ == "__main__":
    main()
