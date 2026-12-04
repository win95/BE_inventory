"""Repository — export_jobs.

Câu SQL gốc (data_api/exports.py:82-95, 236-237, 258-260, 273-274,
284-285; data_api/router.py:484, 506-507; routers/me.py:812, 866):
- count_today: `SELECT COUNT(*) FROM export_jobs WHERE owner_key = ?
  AND status IN ('pending', 'processing', 'done') AND
  date(created_at) = date('now')` (quota ngày, D14).
- create: `INSERT INTO export_jobs (kind, owner_key, tier, format,
  params_json, email) VALUES (?, ?, ?, ?, ?, ?)` (exports.py:94-95).
- get_by_id: `SELECT * FROM export_jobs WHERE id = ?` (D8,
  router.py:484; sai chủ -> 404 ở router).
- get_done_by_id: `SELECT * FROM export_jobs WHERE id = ? AND status
  = 'done'` (router.py:506-507, download).
- list_pending: `SELECT * FROM export_jobs WHERE status = 'pending'
  ORDER BY id LIMIT 5` (exports.py:284-285, worker).
- mark_processing: `UPDATE export_jobs SET status = 'processing',
  attempts = attempts + 1 WHERE id = ?` (exports.py:236-237).
- mark_done: `UPDATE export_jobs SET status = 'done', file_name = ?,
  file_path = ?, done_at = datetime('now') WHERE id = ?`
  (exports.py:258-260).
- mark_failed: `UPDATE export_jobs SET status = ?, last_error = ?
  WHERE id = ?` (exports.py:273-274; status 'failed' khi đủ
  MAX_ATTEMPTS, ngược lại 'pending' — service quyết định).
- file_paths_by_owner: `SELECT file_path FROM export_jobs WHERE
  owner_key = ? AND file_path IS NOT NULL` (me.py:812, thu file để
  xoá sau DELETE).
- delete_by_owner: `DELETE FROM export_jobs WHERE owner_key = ?`
  (me.py:866, DELETE).
"""

from __future__ import annotations

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import ExportJob
from ._common import get_dict, list_dicts, utcnow


async def count_today(session: AsyncSession, owner_key: str) -> int:
    """Số job (pending/processing/done) của chủ trong ngày hiện tại (UTC)."""
    return int(
        await session.scalar(
            select(func.count())
            .select_from(ExportJob)
            .where(
                ExportJob.owner_key == owner_key,
                ExportJob.status.in_(("pending", "processing", "done")),
                func.date(ExportJob.created_at) == func.current_date(),
            )
        )
        or 0
    )


async def create(
    session: AsyncSession,
    *,
    kind: str,
    owner_key: str,
    tier: str,
    format: str,
    params_json: str,
    email: str | None,
) -> int:
    obj = ExportJob(
        kind=kind,
        owner_key=owner_key,
        tier=tier,
        format=format,
        params_json=params_json,
        email=email,
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def get_by_id(session: AsyncSession, job_id: int) -> dict | None:
    return await get_dict(session, select(ExportJob).where(ExportJob.id == job_id))


async def get_done_by_id(session: AsyncSession, job_id: int) -> dict | None:
    return await get_dict(
        session,
        select(ExportJob).where(
            ExportJob.id == job_id, ExportJob.status == "done"
        ),
    )


async def list_pending(session: AsyncSession, limit: int = 5) -> list[dict]:
    return await list_dicts(
        session,
        select(ExportJob)
        .where(ExportJob.status == "pending")
        .order_by(ExportJob.id)
        .limit(limit),
    )


async def mark_processing(session: AsyncSession, job_id: int) -> int:
    result = await session.execute(
        update(ExportJob)
        .where(ExportJob.id == job_id)
        .values(status="processing", attempts=ExportJob.attempts + 1)
    )
    return result.rowcount


async def mark_done(
    session: AsyncSession, job_id: int, file_name: str, file_path: str
) -> int:
    result = await session.execute(
        update(ExportJob)
        .where(ExportJob.id == job_id)
        .values(
            status="done",
            file_name=file_name,
            file_path=file_path,
            done_at=utcnow(),
        )
    )
    return result.rowcount


async def mark_failed(session: AsyncSession, job_id: int, status: str, last_error: str) -> int:
    result = await session.execute(
        update(ExportJob)
        .where(ExportJob.id == job_id)
        .values(status=status, last_error=last_error)
    )
    return result.rowcount


async def file_paths_by_owner(session: AsyncSession, owner_key: str) -> list[str]:
    return list(
        (await session.scalars(
            select(ExportJob.file_path).where(
                ExportJob.owner_key == owner_key,
                ExportJob.file_path.is_not(None),
            )
        )).all()
    )


async def delete_by_owner(session: AsyncSession, owner_key: str) -> int:
    result = await session.execute(
        delete(ExportJob).where(ExportJob.owner_key == owner_key)
    )
    return result.rowcount
