"""ORM read models — fact + dim (Data API /v1)."""

import datetime

from sqlalchemy import BigInteger, Date, DateTime, Float, Integer, String, Text, func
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


class RegionMapping(Base):
    """Miền 3 miền -> tên miền địa lý của ACM (seed từ
    scripts/data/region_mappings.csv)."""

    __tablename__ = "region_mappings"

    region: Mapped[str] = mapped_column(String, primary_key=True)
    region_name: Mapped[str] = mapped_column(String, primary_key=True)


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

# --- ACM sync (Phase 1.5) — bảng đồng bộ từ ACMBASE_URL -------------------
# Một model / function reporting.* (xem Function_define_data_network_acm.sql).
# business_category / mien NULL phía function được sync ghi '' (khóa chính
# không chứa NULL); API map '' lại thành NULL khi trả về.


class CulturePoint(Base):
    """Điểm văn hóa từ Wikidata (CC0) — xem docs/culture-points-wikidata.md.

    PK (qid, type): 1 QID có thể thuộc 2 nhóm (Q10743440 Bến Nhà Rồng
    vừa museum vừa heritage). province = tên tỉnh app (NULL khi P131
    thiếu/không map được); province_code = mã ACM (NULL khi ACM chưa
    sync — endpoint lọc fallback theo tên tỉnh).
    """

    __tablename__ = "culture_points"

    qid: Mapped[str] = mapped_column(String, primary_key=True)
    type: Mapped[str] = mapped_column("type", String, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    province: Mapped[str | None] = mapped_column(String, nullable=True)
    province_code: Mapped[str | None] = mapped_column(String, nullable=True)
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    admin_unit: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_url: Mapped[str] = mapped_column(Text)
    license: Mapped[str] = mapped_column(String, default="CC0")
    attribution: Mapped[str] = mapped_column(String, default="Wikidata, CC0")
    retrieved_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class CultureSyncRun(Base):
    """1 lần chạy sync Wikidata -> culture_points (như AcmSyncRun)."""

    __tablename__ = "culture_sync_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
    finished_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String)
    groups_fetched: Mapped[int] = mapped_column(Integer, default=0)
    rows_written: Mapped[int] = mapped_column(Integer, default=0)
    unmapped_province: Mapped[int] = mapped_column(Integer, default=0)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class AcmTimeseriesDaily(Base):
    __tablename__ = "acm_timeseries_daily"

    period_date: Mapped[str] = mapped_column(Date, primary_key=True)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    avg_views_per_day: Mapped[float] = mapped_column(Float, default=0)
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class AcmProvinceDaily(Base):
    __tablename__ = "acm_province_daily"

    day: Mapped[str] = mapped_column(Date, primary_key=True)
    province_code: Mapped[str] = mapped_column(String, primary_key=True)
    province_name: Mapped[str] = mapped_column(String)
    region_name: Mapped[str | None] = mapped_column(String, nullable=True)
    mien: Mapped[str | None] = mapped_column(String, nullable=True)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    avg_views_per_day: Mapped[float] = mapped_column(Float, default=0)
    places: Mapped[int] = mapped_column(BigInteger, default=0)
    partners: Mapped[int] = mapped_column(BigInteger, default=0)
    top_categories: Mapped[str | None] = mapped_column(Text, nullable=True)
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class AcmCategoryDaily(Base):
    __tablename__ = "acm_category_daily"

    day: Mapped[str] = mapped_column(Date, primary_key=True)
    business_category: Mapped[str] = mapped_column(String, primary_key=True)
    places: Mapped[int] = mapped_column(BigInteger, default=0)
    partners: Mapped[int] = mapped_column(BigInteger, default=0)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    avg_views_per_day: Mapped[float] = mapped_column(Float, default=0)
    views_share_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class AcmMienDaily(Base):
    __tablename__ = "acm_mien_daily"

    day: Mapped[str] = mapped_column(Date, primary_key=True)
    mien: Mapped[str] = mapped_column(String, primary_key=True)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    avg_views_per_day: Mapped[float] = mapped_column(Float, default=0)
    places: Mapped[int] = mapped_column(BigInteger, default=0)
    provinces: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class AcmPlacesCategoryMien(Base):
    __tablename__ = "acm_places_category_mien"

    day: Mapped[str] = mapped_column(Date, primary_key=True)
    business_category: Mapped[str] = mapped_column(String, primary_key=True)
    mien: Mapped[str] = mapped_column(String, primary_key=True)
    places: Mapped[int] = mapped_column(BigInteger, default=0)
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class AcmKpiWindow(Base):
    __tablename__ = "acm_kpi_window"

    window_days: Mapped[int] = mapped_column(Integer, primary_key=True)
    as_of: Mapped[str] = mapped_column(Date, primary_key=True)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    views_prev: Mapped[int] = mapped_column(BigInteger, default=0)
    views_change_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_views_per_day: Mapped[float] = mapped_column(Float, default=0)
    views_per_minute: Mapped[float] = mapped_column(Float, default=0)
    places: Mapped[int] = mapped_column(BigInteger, default=0)
    places_prev: Mapped[int] = mapped_column(BigInteger, default=0)
    partners: Mapped[int] = mapped_column(BigInteger, default=0)
    partners_prev: Mapped[int] = mapped_column(BigInteger, default=0)
    provinces: Mapped[int] = mapped_column(Integer, default=0)
    provinces_total: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class AcmTopPartnersWindow(Base):
    """Top đối tác 1 cửa sổ — 1 dòng / (cửa sổ, as_of, tỉnh, workspace).

    province_code '' = hàng toàn quốc (call sync không truyền tỉnh);
    province_code = mã tỉnh ACM = hàng top-100 của riêng tỉnh đó
    (sync gọi fn_top_partners theo từng tỉnh, limit 100 để re-rank
    theo miền được chính xác). API lọc theo tỉnh chỉ đọc hàng có
    province_code, cộng views/places theo workspace rồi xếp hạng lại.
    """

    __tablename__ = "acm_top_partners_window"

    window_days: Mapped[int] = mapped_column(Integer, primary_key=True)
    as_of: Mapped[str] = mapped_column(Date, primary_key=True)
    province_code: Mapped[str] = mapped_column(String, primary_key=True, default="")
    workspace_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    rank: Mapped[int] = mapped_column(BigInteger)
    workspace_name: Mapped[str | None] = mapped_column(String, nullable=True)
    workspace_class: Mapped[str | None] = mapped_column(String, nullable=True)
    business_category: Mapped[str | None] = mapped_column(String, nullable=True)
    views: Mapped[int] = mapped_column(BigInteger, default=0)
    places: Mapped[int] = mapped_column(BigInteger, default=0)
    synced_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class AcmSyncRun(Base):
    __tablename__ = "acm_sync_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
    finished_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(String)
    functions_called: Mapped[int] = mapped_column(Integer, default=0)
    rows_written: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
