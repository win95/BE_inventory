"""CLI chạy 1 lần đồng bộ Wikidata -> culture_points rồi thoát.

Dùng cho lần sync đầu, cron tuần, kiểm thử:

    python -m app.sync_culture

Wikidata đổi chậm — chu kỳ đề xuất: 1 lần/tuần (cron tay trên máy
tran / deploy). Xem docs/culture-points-wikidata.md.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from .services.culture_sync import run_sync_once

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("awing.sync_culture")


def main(argv: list[str] | None = None) -> int:
    result = asyncio.run(run_sync_once())
    logger.info("culture sync: %s", result)
    return 0 if result["status"] in ("ok", "partial", "skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
