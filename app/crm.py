"""Đồng bộ CRM (BE 14) — hàng đợi trong tiến trình FastAPI (theo kế hoạch"""

import asyncio
import datetime
import json
import logging

from sqlalchemy.ext.asyncio import AsyncSession

import httpx

from . import db
from .core import config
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


def _crm_webhook_url() -> str:
    # Service call: URL webhook Lark Base (token gửi qua header Authorization,
    # không nối vào cuối path — nối path bị Lark trả 404).
    return config.CRM_WEBHOOK_URL.strip().rstrip("/")


def _send_to_crm(payload: dict) -> None:
    # Service call: POST webhook CRM Lark Base; trống env = fake log.
    url = _crm_webhook_url()
    if not url:
        logger.info(
            "[FAKE CRM] lead #%s đã đẩy sang CRM: %s",
            payload.get("lead_id"),
            json.dumps(payload, ensure_ascii=False),
        )
    else:
        # Không log URL/token. Lỗi HTTP raise để hàng đợi retry (fail-open:
        # lead đã ghi nhận + verified, không mất khi webhook chết).
        # Token (nếu có) gửi qua header Authorization: Bearer <token>.
        token = config.CRM_WEBHOOK_TOKEN.strip()
        headers = {"Authorization": f"Bearer {token}"} if token else None
        with httpx.Client(timeout=10, trust_env=False) as client:
            resp = client.post(url, json=payload, headers=headers)
        if resp.status_code >= 300:
            raise RuntimeError(f"CRM webhook HTTP {resp.status_code}")
        # Lark trả HTTP 200 cả khi lỗi (vd thiếu/sai token) — chỉ khác ở
        # "code" != 0 trong JSON. Body không phải JSON thì bỏ qua.
        try:
            body = resp.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and "code" in body and body.get("code") not in (0, "0"):
            raise RuntimeError(
                f"CRM webhook error code {body.get('code')}: {body.get('msg', '')}"
            )
        logger.info("CRM webhook lead #%s OK (%s)", payload.get("lead_id"), resp.status_code)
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
