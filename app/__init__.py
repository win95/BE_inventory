"""Package backend AWING."""

# Re-export để `from app import config` (tests) vẫn chạy sau khi xóa
# file shim app/config.py (wave 3C): config thật ở app/core/config.py.
from .core import config

__all__ = ["config"]
