"""SQLAlchemy declarative base — schema awing."""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

from ..core import config

metadata = MetaData(schema=config.DB_SCHEMA)


class Base(DeclarativeBase):
    metadata = metadata