"""Repository — provinces + province_aliases.

Câu SQL gốc (data_api/labels.py:56-126, 164-178; data_api/params.py:125-126):
- seed_alias: `INSERT OR IGNORE INTO province_aliases (alias, province)
  VALUES (?, ?)` — hiệu lực sau compat là ON CONFLICT (alias)
  DO NOTHING.
- upsert_province: `INSERT OR IGNORE INTO provinces (province, level,
  venues, region) VALUES (?, ?, ?, ?)` — hiệu lực DO NOTHING (xem
  ghi chú ở seed_alias; nhánh DO UPDATE theo bảng trong
  on_conflict_suffix không bao giờ tới vì adapt_sql đã gắn
  ON CONFLICT DO NOTHING trước).
- merge_into: `UPDATE provinces SET venues = COALESCE(venues, 0) + ?,
  level = MAX(COALESCE(level, 1), ?) WHERE province = ?` — LƯU Ý:
  `MAX(a, b)` 2 đối số KHÔNG phải hàm scalar hợp lệ của Postgres
  (MAX chỉ là aggregate); nhánh gộp tỉnh cũ này chưa bao giờ chạy
  được tới cùng nếu có tỉnh cũ. Repo dùng GREATEST (ý đồ hiển nhiên
  của câu gốc) và ghi rõ ở đây + báo cáo wave.
- delete_province: `DELETE FROM provinces WHERE province = ?`.
- update_region_if_blank: `UPDATE provinces SET region = ? WHERE
  province = ? AND (region IS NULL OR region = '')` (backfill).
- exists: `SELECT 1 FROM provinces WHERE province = ?`
  (params.py:125-126, normalize_province).
- get_alias_target / list_aliases / list_province_names / list_all:
  các SELECT phục vụ normalize_provinces + resolve_province.
- resolve_province: logic đầy đủ từ labels.resolve_province — thứ tự
  alias chính xác -> code gập dấu -> nhãn vi gập dấu.
"""

from __future__ import annotations

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from ..models import Province, ProvinceAlias
from ..utils.fold import norm
from . import labels as labels_repo
from ._common import list_column_dicts


def list_all(session: Session) -> list[dict]:
    return list_column_dicts(
        session,
        select(Province.province, Province.level, Province.venues),
    )


def exists(session: Session, province: str) -> bool:
    return (
        session.execute(
            select(Province.province).where(Province.province == province)
        ).first()
        is not None
    )


def get_alias_target(session: Session, alias: str) -> str | None:
    return session.scalar(
        select(ProvinceAlias.province).where(ProvinceAlias.alias == alias)
    )


def list_aliases(session: Session) -> list[dict]:
    return list_column_dicts(
        session, select(ProvinceAlias.alias, ProvinceAlias.province)
    )


def list_province_names(session: Session) -> list[str]:
    return list(
        session.scalars(select(Province.province)).all()
    )


def seed_alias(session: Session, alias: str, province: str) -> str | None:
    """Seed 1 alias; trả alias khi chèn mới, None khi đã có."""
    return session.execute(
        pg_insert(ProvinceAlias)
        .values(alias=alias, province=province)
        .on_conflict_do_nothing(index_elements=["alias"])
        .returning(ProvinceAlias.alias)
    ).scalar_one_or_none()


def upsert_province(
    session: Session,
    province: str,
    level: int,
    venues: int,
    region: str | None,
) -> str | None:
    """INSERT OR IGNORE 1 tỉnh; trả tên tỉnh khi chèn mới, None khi đã có."""
    return session.execute(
        pg_insert(Province)
        .values(province=province, level=level, venues=venues, region=region)
        .on_conflict_do_nothing(index_elements=["province"])
        .returning(Province.province)
    ).scalar_one_or_none()


def merge_into(
    session: Session, target: str, venues: int, level: int
) -> int:
    """Cộng dồn venues + lấy level cao hơn khi gộp tỉnh cũ vào tỉnh mới."""
    result = session.execute(
        update(Province)
        .where(Province.province == target)
        .values(
            venues=func.coalesce(Province.venues, 0) + int(venues or 0),
            level=func.greatest(func.coalesce(Province.level, 1), int(level or 1)),
        )
    )
    return result.rowcount


def delete_province(session: Session, province: str) -> int:
    result = session.execute(
        delete(Province).where(Province.province == province)
    )
    return result.rowcount


def update_region_if_blank(
    session: Session, province: str, region: str
) -> int:
    result = session.execute(
        update(Province)
        .where(
            Province.province == province,
            (Province.region.is_(None)) | (Province.region == ""),
        )
        .values(region=region)
    )
    return result.rowcount


def resolve_province(session: Session, raw: str) -> str | None:
    """Tên vùng miền bất kỳ (vd lead.regions "TP.HCM") -> province code.

    Thứ tự: alias chính xác -> code gập dấu -> nhãn vi gập dấu.
    Không khớp thì None (kẻ gọi ghi log + bỏ qua giá trị đó).
    """
    if not raw or not str(raw).strip():
        return None
    want = norm(str(raw))
    hit = get_alias_target(session, str(raw).strip().lower())
    if hit:
        return hit
    for row in list_aliases(session):
        if norm(row["alias"]) == want:
            return row["province"]
    for code in list_province_names(session):
        if norm(code) == want:
            return code
    for row in labels_repo.list_province_labels(session):
        if norm(row["label_vi"]) == want or norm(row["code"]) == want:
            return row["code"]
    return None
