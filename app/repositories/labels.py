"""Repository — data_labels (nhãn hiển thị dim/code)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import DataLabel
from ._common import list_column_dicts

_LABEL_COLUMNS = {"vi": "label_vi", "en": "label_en"}


def _label_column(locale: str):
    """Cột nhãn theo locale — whitelist 2 giá trị (D-10)."""
    return getattr(DataLabel, _LABEL_COLUMNS.get(locale, "label_vi"))


async def seed_label(
    session: AsyncSession, dim: str, code: str, label_vi: str, label_en: str
) -> tuple[str, str] | None:
    """Seed 1 nhãn; trả (dim, code) khi chèn mới, None khi đã có."""
    return (await session.execute(
        pg_insert(DataLabel)
        .values(dim=dim, code=code, label_vi=label_vi, label_en=label_en)
        .on_conflict_do_nothing(index_elements=["dim", "code"])
        .returning(DataLabel.dim, DataLabel.code)
    )).first()


async def get_label_or_none(
    session: AsyncSession, dim: str, code: str, locale: str = "vi"
) -> str | None:
    """Nhãn hiển thị của (dim, code); None khi chưa có nhãn seed."""
    return await session.scalar(
        select(_label_column(locale)).where(
            DataLabel.dim == dim, DataLabel.code == code
        )
    )


async def get_label(
    session: AsyncSession, dim: str, code: str, locale: str = "vi"
) -> str:
    """Nhãn hiển thị của (dim, code); không có thì trả chính code."""
    value = await get_label_or_none(session, dim, code, locale)
    return value if value else code


async def list_for_dim(
    session: AsyncSession, dim: str, locale: str = "vi"
) -> list[dict]:
    """Toàn bộ (code, label) của một chiều — nguồn cho /v1/meta."""
    return await list_column_dicts(
        session,
        select(DataLabel.code, _label_column(locale).label("label"))
        .where(DataLabel.dim == dim)
        .order_by(DataLabel.code),
    )


async def list_province_labels(session: AsyncSession) -> list[dict]:
    return await list_column_dicts(
        session,
        select(DataLabel.code, DataLabel.label_vi).where(
            DataLabel.dim == "province"
        ),
    )
