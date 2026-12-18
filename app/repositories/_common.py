"""Helper dùng chung cho repositories (module functions + AsyncSession, D-1)."""

from __future__ import annotations

import datetime

from sqlalchemy.ext.asyncio import AsyncSession


def utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def model_to_dict(obj: object) -> dict:
    """ORM object -> dict {tên cột: giá trị} (tương đương SELECT *)."""
    table = type(obj).__table__  # type: ignore[attr-defined]
    return {col.name: getattr(obj, col.name) for col in table.columns}


async def get_dict(session: AsyncSession, stmt) -> dict | None:
    """SELECT * một dòng -> dict | None."""
    obj = (await session.execute(stmt)).scalars().first()
    return model_to_dict(obj) if obj is not None else None


async def list_dicts(session: AsyncSession, stmt) -> list[dict]:
    """SELECT * nhiều dòng -> list[dict]."""
    return [model_to_dict(obj) for obj in (await session.execute(stmt)).scalars().all()]


async def list_column_dicts(session: AsyncSession, stmt) -> list[dict]:
    """SELECT cột cụ thể -> list[dict] (key = tên cột)."""
    return [dict(row) for row in (await session.execute(stmt)).mappings().all()]
