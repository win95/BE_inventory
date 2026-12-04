"""Repository — job_applications.

Câu SQL gốc (routers/registrations.py:187, routers/me.py:589-590,
665, 805, 857):
- create: INSERT 9 cột (registrations.py:187).
- list_by_email: `SELECT id, job_slug, name, file_name, file_size,
  created_at FROM job_applications WHERE email = ? ORDER BY created_at
  DESC, id DESC LIMIT ? OFFSET ?` (me.py:589).
- list_for_export: `SELECT job_slug, file_name, file_size, created_at
  FROM job_applications WHERE email = ? LIMIT ?` (me.py:665).
- file_paths_by_email: `SELECT file_path FROM job_applications WHERE
  email = ?` (me.py:804-805, thu CV để xoá file sau DELETE).
- anonymize_email: `UPDATE job_applications SET email = ?, name =
  '[Đã xoá]', phone = NULL WHERE email = ?` (me.py:857, DELETE).
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import JobApplication
from ._common import list_column_dicts


async def create(
    session: AsyncSession,
    *,
    job_slug: str,
    name: str,
    email: str,
    phone: str | None,
    cover_note: str | None,
    file_path: str,
    file_name: str,
    file_size: int,
    consent: bool,
) -> int:
    obj = JobApplication(
        job_slug=job_slug,
        name=name,
        email=email,
        phone=phone,
        cover_note=cover_note,
        file_path=file_path,
        file_name=file_name,
        file_size=file_size,
        consent=1 if consent else 0,
    )
    session.add(obj)
    await session.flush()
    return obj.id


async def list_by_email(
    session: AsyncSession, email: str, limit: int, offset: int
) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            JobApplication.id,
            JobApplication.job_slug,
            JobApplication.name,
            JobApplication.file_name,
            JobApplication.file_size,
            JobApplication.created_at,
        )
        .where(JobApplication.email == email)
        .order_by(JobApplication.created_at.desc(), JobApplication.id.desc())
        .limit(limit)
        .offset(offset),
    )


async def list_for_export(session: AsyncSession, email: str, limit: int) -> list[dict]:
    return await list_column_dicts(
        session,
        select(
            JobApplication.job_slug,
            JobApplication.file_name,
            JobApplication.file_size,
            JobApplication.created_at,
        )
        .where(JobApplication.email == email)
        .limit(limit),
    )


async def file_paths_by_email(session: AsyncSession, email: str) -> list[str]:
    return list(
        (await session.scalars(
            select(JobApplication.file_path).where(JobApplication.email == email)
        )).all()
    )


async def anonymize_email(session: AsyncSession, anon_email: str, email: str) -> int:
    result = await session.execute(
        update(JobApplication)
        .where(JobApplication.email == email)
        .values(email=anon_email, name="[Đã xoá]", phone=None)
    )
    return result.rowcount
