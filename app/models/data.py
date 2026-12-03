"""ORM read models — fact + dim (Data API /v1)."""

from sqlalchemy import Date, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class FactDailyMetrics(Base):
    __tablename__ = "fact_daily_metrics"

    date: Mapped[str] = mapped_column(Date, primary_key=True)
    province: Mapped[str] = mapped_column(String, primary_key=True)
    venue_type: Mapped[str] = mapped_column(String, primary_key=True)
    connections: Mapped[int] = mapped_column(Integer, default=0)
    views: Mapped[int] = mapped_column(Integer, default=0)
    venues: Mapped[int] = mapped_column(Integer, default=0)
    partners: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String, default="dwh")


class AggNationalDaily(Base):
    __tablename__ = "agg_national_daily"

    date: Mapped[str] = mapped_column(Date, primary_key=True)
    connections: Mapped[int] = mapped_column(Integer, default=0)
    views: Mapped[int] = mapped_column(Integer, default=0)
    venues: Mapped[int] = mapped_column(Integer, default=0)
    partners: Mapped[int] = mapped_column(Integer, default=0)
    provinces_covered: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String, default="dwh")


class FactHex(Base):
    __tablename__ = "fact_hex"

    date: Mapped[str] = mapped_column(Date, primary_key=True)
    res: Mapped[int] = mapped_column(Integer, primary_key=True)
    h3_index: Mapped[str] = mapped_column(String, primary_key=True)
    province: Mapped[str] = mapped_column(String)
    connections: Mapped[int] = mapped_column(Integer, default=0)
    venues: Mapped[int] = mapped_column(Integer, default=0)
    source: Mapped[str] = mapped_column(String, default="dwh")


class Province(Base):
    __tablename__ = "provinces"

    province: Mapped[str] = mapped_column(String, primary_key=True)
    level: Mapped[int] = mapped_column(Integer)
    venues: Mapped[int] = mapped_column(Integer, default=0)
    region: Mapped[str | None] = mapped_column(String, nullable=True)


class VenueType(Base):
    __tablename__ = "venue_types"

    type: Mapped[str] = mapped_column("type", String, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)


class ProvinceAlias(Base):
    """Alias tỉnh -> tỉnh chuẩn (seed từ scripts/data/province_aliases.csv)."""

    __tablename__ = "province_aliases"

    alias: Mapped[str] = mapped_column(String, primary_key=True)
    province: Mapped[str] = mapped_column(String)


class DataLabel(Base):
    __tablename__ = "data_labels"

    dim: Mapped[str] = mapped_column(String, primary_key=True)
    code: Mapped[str] = mapped_column(String, primary_key=True)
    label_vi: Mapped[str] = mapped_column(Text)
    label_en: Mapped[str] = mapped_column(Text)


class IndustryStat(Base):
    """Một dòng / ngành — đủ cột theo db/awing_schema.sql.

    Trước đây chỉ map cột `industry` (PK); 3 cột số dùng cho seed/ETL
    ngoài BE, BE chỉ đọc tên ngành qua dims_repo.
    """

    __tablename__ = "industry_stats"

    industry: Mapped[str] = mapped_column(String, primary_key=True)
    engagement: Mapped[float | None] = mapped_column(Float, nullable=True)
    reach: Mapped[int | None] = mapped_column(Integer, nullable=True)
    impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AdFormat(Base):
    """Một dòng / định dạng quảng cáo — đủ cột theo db/awing_schema.sql.

    Trước đây chỉ map `id, name`; 4 cột còn lại dùng cho seed/ETL
    ngoài BE, BE chỉ đọc tên định dạng qua dims_repo.
    """

    __tablename__ = "ad_formats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    metric_label: Mapped[str] = mapped_column(String, default="Engagement")
    metric_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)