"""Thời gian UTC thống nhất (D6, wave 3C)."""

from __future__ import annotations

import datetime


def now() -> datetime.datetime:
    """Thời điểm hiện tại, aware UTC."""
    return datetime.datetime.now(datetime.UTC)


def as_aware(value: datetime.datetime) -> datetime.datetime:
    """Datetime từ repo là native của driver; naive thì coi như UTC để"""
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.UTC)
    return value
