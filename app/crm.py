"""Đồng bộ CRM (BE 14) — hàng đợi trong tiến trình FastAPI (theo kế hoạch
R1: không dùng BullMQ/Redis ở R1, thay bằng bảng crm_jobs + tác vụ nền,
cùng mẫu vòng lặp nền đang chạy).

Hiện GIẢ LẬP (tran cho phép fake API/data, 23/11/2026 — chưa chốt CRM nào,
quyết định #1): "gửi" nghĩa là ghi log đầy đủ payload + thông báo sales,
rồi đánh sent. Khi chốt CRM thật, thay thân hàm _send_to_crm bằng client
thật (giữ nguyên tên hàm + chữ ký) — router và worker không đổi.

Worker: mỗi 30 giây lấy job pending tới hạn, gửi, thất bại thì retry theo
cấp số nhân (2^n phút), tối đa 5 lần rồi đánh failed để xem lại tay.
"""

import asyncio
import datetime
import json
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from . import db
from .core.constants import (
    CRM_MAX_ATTEMPTS,
    CRM_RETRY_BACKOFF_BASE_MINUTES,
    CRM_WORKER_BATCH_LIMIT,
    WORKER_INTERVAL_SECONDS,
)
from .repositories import crm as crm_repo

logger = logging.getLogger("awing.crm")


async def queue_lead_sync(session: AsyncSession, lead_id: int, payload: dict) -> int:
    """Đưa lead vào hàng đợi đẩy CRM. Trả job id."""
    job_id = await crm_repo.queue_lead_sync(
        session, lead_id, json.dumps(payload, ensure_ascii=False)
    )
    await session.commit()
    return job_id


async def queue_outbox(session: AsyncSession, kind: str, ref_id: int, payload: dict) -> int:
    """Đưa một tác vụ CRM/HR chung vào hàng đợi (BE 15-16). Trả job id."""
    outbox_id = await crm_repo.queue_outbox(
        session, kind, ref_id, json.dumps(payload, ensure_ascii=False)
    )
    await session.commit()
    return outbox_id


def _send_to_outbox(kind: str, payload: dict) -> None:
    # GIẢ LẬP (chưa chốt CRM/HR): ghi log = đã "đẩy".
    if kind == "event_registration":
        logger.info(
            "[FAKE CRM] đăng ký sự kiện #%s đã đẩy sang CRM: %s",
            payload.get("registration_id"),
            json.dumps(payload, ensure_ascii=False),
        )
    elif kind == "job_application":
        logger.info(
            "[FAKE HR] hồ sơ ứng tuyển #%s đã đẩy sang HR: %s",
            payload.get("application_id"),
            json.dumps(payload, ensure_ascii=False),
        )
    elif kind == "account_created":
        # R2-3: lead đã có trong CRM từ lúc verify — đây là UPDATE, không
        # tạo lead mới.
        logger.info(
            "[FAKE CRM] tài khoản #%s tạo từ lead #%s (UPDATE): %s",
            payload.get("account_id"),
            payload.get("lead_id"),
            json.dumps(payload, ensure_ascii=False),
        )
    elif kind == "lead_profile_updated":
        logger.info(
            "[FAKE CRM] hồ sơ tài khoản #%s cập nhật (UPDATE): %s",
            payload.get("account_id"),
            json.dumps(payload, ensure_ascii=False),
        )
    elif kind == "account_deleted":
        logger.info(
            "[FAKE CRM] tài khoản #%s đã xoá (DELETE — không chứa email thật): %s",
            payload.get("account_id"),
            json.dumps(payload, ensure_ascii=False),
        )
    else:
        logger.info("[FAKE CRM] outbox %s: %s", kind, json.dumps(payload, ensure_ascii=False))


def _send_to_crm(payload: dict) -> None:
    # GIẢ LẬP: chưa có CRM thật. Ghi log = đã "đẩy" + báo sales.
    logger.info(
        "[FAKE CRM] lead #%s đã đẩy sang CRM: %s",
        payload.get("lead_id"),
        json.dumps(payload, ensure_ascii=False),
    )
    logger.info(
        "[FAKE CRM] SALES NOTIFY: lead mới #%s — %s (%s, %s)",
        payload.get("lead_id"),
        payload.get("name"),
        payload.get("email"),
        payload.get("company"),
    )


async def _mark_failed(session: AsyncSession, table: str, row, exc: Exception) -> None:
    attempts = row["attempts"] + 1
    if attempts >= CRM_MAX_ATTEMPTS:
        status = "failed"
        next_retry = row["next_retry_at"]
    else:
        status = "pending"
        next_retry = datetime.datetime.now(
            datetime.UTC
        ) + datetime.timedelta(minutes=CRM_RETRY_BACKOFF_BASE_MINUTES**attempts)
    logger.warning("CRM job #%s lỗi (lần %s): %s", row["id"], attempts, exc)
    await crm_repo.mark_failed(
        session,
        table=table,
        row_id=row["id"],
        attempts=attempts,
        status=status,
        next_retry_at=next_retry,
        last_error=str(exc),
    )


async def _process_due_jobs() -> None:
    session = db.connect()
    try:
        rows = await crm_repo.list_due_jobs(session, CRM_WORKER_BATCH_LIMIT)
        for row in rows:
            try:
                payload = json.loads(row["payload"])
                _send_to_crm(payload)
                await crm_repo.mark_job_sent(session, row["id"])
            except Exception as exc:  # noqa: BLE001 - job lỗi thì retry
                await _mark_failed(session, "crm_jobs", row, exc)
            await session.commit()
        # Hàng đợi chung BE 15-16 (đăng ký sự kiện, nộp CV) — cùng luật retry.
        outbox = await crm_repo.list_due_outbox(session, CRM_WORKER_BATCH_LIMIT)
        for row in outbox:
            try:
                payload = json.loads(row["payload"])
                _send_to_outbox(row["kind"], payload)
                await crm_repo.mark_outbox_sent(session, row["id"])
            except Exception as exc:  # noqa: BLE001 - job lỗi thì retry
                await _mark_failed(session, "crm_outbox", row, exc)
            await session.commit()
    finally:
        await session.close()


class CrmWorker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running = False

    async def _loop(self) -> None:
        while self._running:
            try:
                await _process_due_jobs()
            except Exception:
                logger.exception("CRM worker: kỳ xử lý lỗi")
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


crm_worker = CrmWorker()
