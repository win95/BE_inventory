"""Job xuất file (BE 37-38, LEAD-03 / RES-03).

- POST /v1/exports tạo job nền (background worker trong tiến trình — cùng
  mẫu CrmWorker, không BullMQ/Redis — D-R2-06).
- Nội dung file LỌC THEO TẦNG Ở SERVER: worker chạy lại đúng hàm query
  của /v1/* với identity của chủ job (không đọc thẳng fact) — query nay
  đọc bảng acm_* (Phase 1.5 rewire), cùng luật metric/chiều như endpoint
  (metric/chiều không có nguồn -> file chỉ có header + note trong tiêu đề).
- Hạn mức ngày kiểm tra ở server (ma trận §6.3: Lead 3/ngày, Tài khoản 5/ngày).
- Link tải có chữ ký HMAC + hết hạn 7 ngày (BE 38 — dùng chung cho cả
  'data' lẫn 'report'). Email GIẢ LẬP như R1 (ghi log [FAKE EMAIL]).
- Ghi job ở app DB (DATABASE_URL) — không bao giờ write vào ACM
  (tran chốt 23:25); job `processing` ở app DB, query nội dung đọc bảng
  acm_* đã đồng bộ trong DATABASE_URL (Phase 1.5 rewire).
"""

import asyncio
import base64
import csv
import datetime
import hashlib
import hmac
import io
import json
import logging
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from .. import db
from .. import email as email_mod
from ..core import config
from ..core.exceptions import QuotaError
from ..dependencies.auth import Identity, deny
from ..repositories import export_jobs as export_jobs_repo
from ..repositories import leads as leads_repo
from ..repositories import provinces as provinces_repo
from . import queries
from .vn_tz import VN_TZ

logger = logging.getLogger("awing.data_api.exports")

WORKER_INTERVAL_SECONDS = 30
MAX_ATTEMPTS = 3

# Re-export để router bắt exports.QuotaError như cũ (class gốc ở core).
__all__ = ["QuotaError"]


def _exports_dir() -> Path:
    path = Path(config.EXPORTS_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def sign_token(job_id: int) -> str:
    """Link tải có chữ ký: <job_id>.<exp_epoch>.<hmac> (hết hạn 7 ngày)."""
    exp = int(
        (datetime.datetime.now(VN_TZ) + datetime.timedelta(days=config.EXPORT_LINK_TTL_DAYS)).timestamp()
    )
    payload = f"{job_id}:{exp}"
    sig = hmac.new(config.JWT_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    raw = f"{job_id}.{exp}.{sig}"
    return base64.urlsafe_b64encode(raw.encode()).decode()


def verify_token(token: str) -> int | None:
    """Trả job_id khi chữ ký + hạn còn hiệu lực, ngược lại None."""
    try:
        raw = base64.urlsafe_b64decode(token.encode()).decode()
        job_id_s, exp_s, sig = raw.split(".")
        job_id = int(job_id_s)
        exp = int(exp_s)
    except (ValueError, TypeError):
        return None
    if exp < int(datetime.datetime.now(VN_TZ).timestamp()):
        return None
    payload = f"{job_id}:{exp}"
    want = hmac.new(config.JWT_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(want, sig):
        return None
    return job_id


async def create_job(
    session: AsyncSession, identity: Identity, kind: str, fmt: str,
    params: dict, email: str | None,
) -> int:
    """Tạo job xuất file sau khi kiểm tra hạn mức ngày ở server."""
    from ..permissions import policy

    limit = policy.EXPORT_DAILY_LIMIT[identity.tier]
    used = await export_jobs_repo.count_today(session, identity.owner_key)
    if used >= limit:
        deny("export_quota", tier=identity.tier, owner=identity.owner_key,
             used=used, limit=limit)
        raise QuotaError(
            f"Hết lượt xuất file hôm nay ({used}/{limit} lần cho tầng {identity.tier})."
        )
    job_id = await export_jobs_repo.create(
        session, kind=kind, owner_key=identity.owner_key, tier=identity.tier,
        format=fmt, params_json=json.dumps(params, ensure_ascii=False), email=email,
    )
    await session.commit()
    return job_id


def job_public(row: dict) -> dict:
    """Row job (dict repo, hoặc PgRow dict-like từ router) -> body public.

    Không trả params_json/owner_key/email/file_path.
    """
    return {
        "job_id": row["id"],
        "kind": row["kind"],
        "format": row["format"],
        "status": row["status"],
        "created_at": row["created_at"],
        "done_at": row["done_at"],
        "download_token": sign_token(row["id"]) if row["status"] == "done" else None,
        "last_error": row["last_error"],
    }


async def _identity_for_job(session: AsyncSession, row: dict) -> Identity | None:
    """Dựng lại identity của chủ job để chạy query lọc theo tầng."""
    if row["tier"] == "lead":
        try:
            lead_id = int(row["owner_key"].split(":", 1)[1])
        except (ValueError, IndexError):
            return None
        lead = await leads_repo.get_by_id(session, lead_id)
        if lead is None:
            return None
        regions: list[str] = []
        try:
            raw_regions = json.loads(lead["regions"] or "[]")
        except (ValueError, TypeError):
            raw_regions = []
        for raw in raw_regions or []:
            code = await provinces_repo.resolve_province(session, str(raw))
            if code:
                regions.append(code)
        return Identity(tier="lead", lead_id=lead["id"], email=lead["email"],
                        industry=(lead["industry"] or None), regions=sorted(set(regions)))
    email = row["owner_key"]
    # BE 40c: owner_key của job tầng account là email — dựng identity
    # từ email, không lookup bảng users (đã bỏ).
    return Identity(tier="account", email=email)


async def _rows_for_export(session: AsyncSession, identity: Identity, params: dict):
    """Chạy lại query /v1/* với identity chủ job — nội dung file đã lọc tầng."""
    view = params.get("view", "breakdown")
    metric = params.get("metric", "connections")
    if view == "timeseries":
        data = await queries.timeseries(
            session, identity, metric, params.get("from"), params.get("to"),
            params.get("region"), params.get("province"), params.get("venue_type"),
            params.get("granularity", "day"),
        )
        rows = [{"period": p["period"], "value": p["value"],
                 "prev_value": p["prev_value"], "diff_pct": p["diff_pct"]}
                for p in data["points"]]
        columns = [("period", "Kỳ"), ("value", "Giá trị"),
                   ("prev_value", "Kỳ trước"), ("diff_pct", "Chênh lệch %")]
        title = f"Timeseries {metric} ({data['from']} – {data['to']})"
        if data.get("note"):
            title += f" — {data['note']}"
        return rows, columns, title
    data = await queries.breakdown(
        session, identity, metric, params.get("by", "venue_type"), params.get("split_by"),
        params.get("from"), params.get("to"), params.get("region"),
        params.get("province"), params.get("venue_type"),
    )
    rows = [{"key": r["key"], "label": r["label"], "value": r["value"],
             "share_pct": r.get("share_pct"),
             "split_key": r.get("split_key"), "split_label": r.get("split_label")}
            for r in data["rows"]]
    if data.get("other"):
        rows.append({"key": "other", "label": "Khác", "value": data["other"]["value"],
                     "share_pct": data["other"].get("share_pct"),
                     "split_key": None, "split_label": None})
    columns = [("label", "Nhóm"), ("value", "Giá trị"), ("share_pct", "Tỷ trọng %")]
    if params.get("split_by"):
        columns.insert(1, ("split_label", "Chia theo"))
    title = (
        f"Breakdown {metric} theo {params.get('by', 'venue_type')} "
        f"({data['from']} – {data['to']})"
    )
    if data.get("note"):
        title += f" — {data['note']}"
    return rows, columns, title


def build_csv(rows: list[dict], columns: list[tuple[str, str]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([header for _, header in columns])
    for row in rows:
        writer.writerow([row.get(key, "") for key, _ in columns])
    return buf.getvalue().encode("utf-8-sig")


def build_xlsx(rows: list[dict], columns: list[tuple[str, str]], title: str) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append([title])
    ws.append([header for _, header in columns])
    for row in rows:
        ws.append([row.get(key, "") for key, _ in columns])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_pdf(rows: list[dict], columns: list[tuple[str, str]], title: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, title=title)
    styles = getSampleStyleSheet()
    story = [Paragraph(title, styles["Title"]), Spacer(1, 12)]
    data = [[header for _, header in columns]]
    for row in rows:
        data.append([str(row.get(key, "")) for key, _ in columns])
    table = Table(data, repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8212B")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
    ]))
    story.append(table)
    doc.build(story)
    return buf.getvalue()


_BUILDERS = {"csv": build_csv, "xlsx": build_xlsx, "pdf": build_pdf}


async def _process_one_job(session: AsyncSession, row: dict) -> None:
    job_id = row["id"]
    await export_jobs_repo.mark_processing(session, job_id)
    await session.commit()
    try:
        identity = await _identity_for_job(session, row)
        if identity is None:
            raise RuntimeError("Không dựng được identity của chủ job (lead/user đã mất).")
        params = json.loads(row["params_json"])
        rows, columns, title = await _rows_for_export(session, identity, params)
        fmt = row["format"]
        if fmt == "csv":
            content = build_csv(rows, columns)
        elif fmt == "xlsx":
            content = build_xlsx(rows, columns, title)
        else:
            content = build_pdf(rows, columns, title)
        stamp = datetime.datetime.now(VN_TZ).strftime("%Y%m%d_%H%M%S")
        file_name = f"awing-data-{job_id}-{stamp}.{fmt}"
        file_path = _exports_dir() / file_name
        await asyncio.to_thread(file_path.write_bytes, content)
        # file_path trong DB chỉ lưu tên file (như SQL gốc), không phải đường dẫn đầy đủ.
        await export_jobs_repo.mark_done(session, job_id, file_name, file_name)
        await session.commit()
        # Gửi link qua email GIẢ LẬP (như R1): chỉ ghi log, không gửi thật.
        if row["email"]:
            token = sign_token(job_id)
            link = f"{config.FRONTEND_URL}/api/backend/v1/exports/{job_id}/download?token={token}"
            email_mod.send_export_email(row["email"], link, fmt)
        logger.info("[DATA_API_EXPORT] job #%s xong: %s (%s bytes).", job_id, file_name, len(content))
    except Exception as exc:  # noqa: BLE001 - job lỗi thì retry tối đa MAX_ATTEMPTS
        attempts = row["attempts"] + 1
        status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
        await export_jobs_repo.mark_failed(session, job_id, status, str(exc))
        await session.commit()
        logger.warning("[DATA_API_EXPORT] job #%s lỗi (lần %s): %s", job_id, attempts, exc)


async def _process_due_jobs() -> None:
    session = db.connect()
    try:
        rows = await export_jobs_repo.list_pending(session)
        for row in rows:
            await _process_one_job(session, row)
    finally:
        await session.close()


class ExportWorker:
    """Worker job xuất file (cùng mẫu CrmWorker): mỗi 30s xử lý job pending."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False

    async def _loop(self) -> None:
        while self._running:
            try:
                await _process_due_jobs()
            except Exception:
                logger.exception("Export worker: kỳ xử lý lỗi")
            await asyncio.sleep(WORKER_INTERVAL_SECONDS)

    def start(self) -> None:
        if self._task is not None:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


export_worker = ExportWorker()
