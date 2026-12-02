"""Múi giờ VN dùng chung (export jobs, log)."""

import datetime

try:
    from zoneinfo import ZoneInfo
except ImportError:  # noqa: BLE001
    ZoneInfo = None  # type: ignore[assignment]

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh") if ZoneInfo is not None else datetime.timezone(
    datetime.timedelta(hours=7)
)