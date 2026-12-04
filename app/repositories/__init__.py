"""Repositories — module functions + AsyncSession (D-1), theo mẫu facts_repo/dims_repo.

Quy ước chung (xem _common.py): đọc -> dict | None / list[dict],
tạo mới -> id (int, None khi ON CONFLICT DO NOTHING bỏ qua),
cập nhật/xoá -> rowcount; không trả ORM model; không commit/rollback.

Phân loại theo session ROLE (quyết định 2-DB, tran chốt 2026-12-03 23:25):
- READ-ONLY (chỉ đọc, ứng viên dùng read session ACM khi /v1 bind sang
  ACM ở wave sau): facts_repo, dims_repo, labels (chỉ hàm đọc),
  provinces (chỉ hàm đọc). Các hàm seed trong labels/provinces
  (seed_label, seed_alias, upsert_province, merge_into...) là WRITE
  lúc boot — chúng đi qua app session (init_db), không qua ACM.
- CÓ WRITE (bắt buộc write session = app DB, không bao giờ qua ACM):
  leads, otps, consents, crm, newsletter, contacts, events, jobs,
  grants, views, access_log, documents, activation_tokens,
  deleted_accounts, webhook_events, export_jobs.
  Riêng access_log + export_jobs: đường GHI của /v1 (data_access_log,
  bản ghi export_jobs) ở lại DATABASE_URL vì ACM read-only.
Phase 1: mọi repo vẫn nhận session từ DATABASE_URL; chưa repo nào
bind sang ACM.
"""

from . import (
    access_log,
    activation_tokens,
    consents,
    contacts,
    crm,
    deleted_accounts,
    dims_repo,
    documents,
    events,
    export_jobs,
    facts_repo,
    grants,
    jobs,
    labels,
    leads,
    newsletter,
    otps,
    provinces,
    views,
    webhook_events,
)

__all__ = [
    "access_log",
    "activation_tokens",
    "consents",
    "contacts",
    "crm",
    "deleted_accounts",
    "dims_repo",
    "documents",
    "events",
    "export_jobs",
    "facts_repo",
    "grants",
    "jobs",
    "labels",
    "leads",
    "newsletter",
    "otps",
    "provinces",
    "views",
    "webhook_events",
]
