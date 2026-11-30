"""Job xuất file (BE 37-38, LEAD-03 / RES-03).

- POST /v1/exports tạo job nền (background worker trong tiến trình — cùng
  mẫu CrmWorker, không BullMQ/Redis — D-R2-06).
- Nội dung file LỌC THEO TẦNG Ở SERVER: worker chạy lại đúng hàm query
  của /v1/* với identity của chủ job (không đọc thẳng fact).
- Hạn mức ngày kiểm tra ở server (ma trận §6.3: Lead 3/ngày, Tài khoản 5/ngày).
- Link tải có chữ ký HMAC + hết hạn 7 ngày (BE 38 — dùng chung cho cả
  'data' lẫn 'report'). Email GIẢ LẬP như R1 (ghi log [FAKE EMAIL]).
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
import sqlite3
from pathlib import Path

from .. import config, db, email as email_mod
from . import queries
from .etl import VN_TZ
from .tiers import Identity, deny

logger = logging.getLogger("awing.data_api.exports")

WORKER_INTERVAL_SECONDS = 30
MAX_ATTEMPTS = 3


class QuotaError(Exception):
    pass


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


def create_job(
    conn: sqlite3.Connection, identity: Identity, kind: str, fmt: str,
    params: dict, email: str | None,
) -> int:
    """Tạo job xuất file sau khi kiểm tra hạn mức ngày ở server."""
    from . import policy

    limit = policy.EXPORT_DAILY_LIMIT[identity.tier]
    used = conn.execute(
        "SELECT COUNT(*) FROM export_jobs WHERE owner_key = ? "
        "AND status IN ('pending', 'processing', 'done') "
        "AND date(created_at) = date('now')",
        (identity.owner_key,),
    ).fetchone()[0]
    if used >= limit:
        deny("export_quota", tier=identity.tier, owner=identity.owner_key,
             used=used, limit=limit)
        raise QuotaError(
            f"Hết lượt xuất file hôm nay ({used}/{limit} lần cho tầng {identity.tier})."
        )
    cur = conn.execute(
        "INSERT INTO export_jobs (kind, owner_key, tier, format, params_json, email) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (kind, identity.owner_key, identity.tier, fmt,
         json.dumps(params, ensure_ascii=False), email),
    )
    conn.commit()
    return cur.lastrowid


def job_public(row: sqlite3.Row) -> dict:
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


def _identity_for_job(conn: sqlite3.Connection, row: sqlite3.Row) -> Identity | None:
    """Dựng lại identity của chủ job để chạy query lọc theo tầng."""
    from . import labels

    if row["tier"] == "lead":
        try:
            lead_id = int(row["owner_key"].split(":", 1)[1])
        except (ValueError, IndexError):
            return None
        lead = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if lead is None:
            return None
        regions: list[str] = []
        try:
            raw_regions = json.loads(lead["regions"] or "[]")
        except (ValueError, TypeError):
            raw_regions = []
        for raw in raw_regions or []:
            code = labels.resolve_province(conn, str(raw))
            if code:
                regions.append(code)
        return Identity(tier="lead", lead_id=lead["id"], email=lead["email"],
                        industry=(lead["industry"] or None), regions=sorted(set(regions)))
    email = row["owner_key"]
    user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if user is None:
        return None
    return Identity(tier="account", user_id=user["id"], email=email)


def _rows_for_export(conn: sqlite3.Connection, identity: Identity, params: dict):
    """Chạy lại query /v1/* với identity chủ job — nội dung file đã lọc tầng."""
    view = params.get("view", "breakdown")
    metric = params.get("metric", "connections")
    if view == "timeseries":
        data = queries.timeseries(
            conn, identity, metric, params.get("from"), params.get("to"),
            params.get("region"), params.get("province"), params.get("venue_type"),
            params.get("granularity", "day"),
        )
        rows = [{"period": p["period"], "value": p["value"],
                 "prev_value": p["prev_value"], "diff_pct": p["diff_pct"]}
                for p in data["points"]]
        columns = [("period", "Kỳ"), ("value", "Giá trị"),
                   ("prev_value", "Kỳ trước"), ("diff_pct", "Chênh lệch %")]
        return rows, columns, f"Timeseries {metric} ({data['from']} – {data['to']})"
    data = queries.breakdown(
        conn, identity, metric, params.get("by", "venue_type"), params.get("split_by"),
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
    return rows, columns, f"Breakdown {metric} theo {params.get('by', 'venue_type')} " \
        f"({data['from']} – {data['to']})"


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
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from reportlab.lib import colors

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


def _process_one_job(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    job_id = row["id"]
    conn.execute(
        "UPDATE export_jobs SET status = 'processing', attempts = attempts + 1 WHERE id = ?",
        (job_id,),
    )
    conn.commit()
    try:
        identity = _identity_for_job(conn, row)
        if identity is None:
            raise RuntimeError("Không dựng được identity của chủ job (lead/user đã mất).")
        params = json.loads(row["params_json"])
        rows, columns, title = _rows_for_export(conn, identity, params)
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
        file_path.write_bytes(content)
        conn.execute(
            "UPDATE export_jobs SET status = 'done', file_name = ?, file_path = ?, "
            "done_at = datetime('now') WHERE id = ?",
            (file_name, file_name, job_id),
        )
        conn.commit()
        # Gửi link qua email GIẢ LẬP (như R1): chỉ ghi log, không gửi thật.
        if row["email"]:
            token = sign_token(job_id)
            link = f"{config.FRONTEND_URL}/api/backend/v1/exports/{job_id}/download?token={token}"
            email_mod.send_export_email(row["email"], link, fmt)
        logger.info("[DATA_API_EXPORT] job #%s xong: %s (%s bytes).", job_id, file_name, len(content))
    except Exception as exc:  # noqa: BLE001 - job lỗi thì retry tối đa MAX_ATTEMPTS
        attempts = row["attempts"] + 1
        status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
        conn.execute(
            "UPDATE export_jobs SET status = ?, last_error = ? WHERE id = ?",
            (status, str(exc), job_id),
        )
        conn.commit()
        logger.warning("[DATA_API_EXPORT] job #%s lỗi (lần %s): %s", job_id, attempts, exc)


def _process_due_jobs() -> None:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT * FROM export_jobs WHERE status = 'pending' ORDER BY id LIMIT 5"
        ).fetchall()
        for row in rows:
            _process_one_job(conn, row)
    finally:
        conn.close()


class ExportWorker:
    """Worker job xuất file (cùng mẫu CrmWorker): mỗi 30s xử lý job pending."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False

    async def _loop(self) -> None:
        while self._running:
            try:
                _process_due_jobs()
            except Exception:  # noqa: BLE001 - kỳ lỗi thì bỏ qua, kỳ sau bù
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
