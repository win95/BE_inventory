"""ORM model — khóa MCP API (MCP server /mcp, 2026-12-04).

Bảng ``mcp_api_keys`` (db/awing_schema.sql): chỉ lưu ``key_id`` (jti trong
JWT), KHÔNG lưu plaintext key. Key trả về 1 lần duy nhất lúc generate
(xem app/services/mcp_keys.py). Thu hồi = set ``revoked_at`` (soft revoke,
giữ audit), không xóa row.
"""

import datetime
import uuid

from sqlalchemy import DateTime, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class McpApiKey(Base):
    __tablename__ = "mcp_api_keys"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid, primary_key=True, server_default=func.gen_random_uuid()
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    key_id: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    # BLOCK-3 (2026-12-04): hạn sống khóa. NULL = khóa tạo trước khi có
    # expiry (không hạn, vẫn dùng được) — xem app/services/mcp_keys.py.
    expires_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime.datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
