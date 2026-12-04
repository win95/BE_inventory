"""ORM models — dữ liệu tài khoản /v1/me (grants, views, log, consents).

Map đúng db/awing_schema.sql (unlock_grants, saved_views,
data_access_log, document_views, consents, identity_audit).
Relationship chỉ khi DDL có FK thật: unlock_grants.lead_id,
saved_views.lead_id, data_access_log.lead_id, document_views.lead_id
đều REFERENCES leads(id); consents và identity_audit không có FK.
"""

from __future__ import annotations

import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base
from .leads import Lead


class UnlockGrant(Base):
    __tablename__ = "unlock_grants"
    __table_args__ = (UniqueConstraint("email", "dimension", "value"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String)
    dimension: Mapped[str] = mapped_column(String)
    value: Mapped[str] = mapped_column(String)
    source: Mapped[str] = mapped_column(String)
    lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id"), nullable=True
    )
    granted_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )

    lead: Mapped[Lead | None] = relationship("Lead")


class SavedView(Base):
    __tablename__ = "saved_views"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String)
    lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id"), nullable=True
    )
    name: Mapped[str | None] = mapped_column(String, nullable=True)
    filters_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
    updated_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )

    lead: Mapped[Lead | None] = relationship("Lead")


class DataAccessLog(Base):
    __tablename__ = "data_access_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String)
    lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id"), nullable=True
    )
    endpoint: Mapped[str] = mapped_column(String)
    filters_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    viewed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )

    lead: Mapped[Lead | None] = relationship("Lead")


class DocumentView(Base):
    __tablename__ = "document_views"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String)
    lead_id: Mapped[int | None] = mapped_column(
        ForeignKey("leads.id"), nullable=True
    )
    resource_type: Mapped[str | None] = mapped_column(String, nullable=True)
    resource_slug: Mapped[str | None] = mapped_column(String, nullable=True)
    viewed_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )

    lead: Mapped[Lead | None] = relationship("Lead")


class Consent(Base):
    """Bảng consents hợp nhất (key email) — khác lead_consents (key lead_id)."""

    __tablename__ = "consents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String)
    purpose: Mapped[str] = mapped_column(String)
    granted: Mapped[int] = mapped_column(Integer)
    source: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )


class IdentityAudit(Base):
    __tablename__ = "identity_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_email: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    detail_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
