"""CLI chạy 1 lần đồng bộ ACM -> App DB rồi thoát.

Dùng cho backfill lần đầu, deploy, kiểm thử (D-SYNC-03/05):

    python -m app.sync_acm              # sync N ngày gần nhất (ACM_SYNC_DAYS)
    python -m app.sync_acm --days 730   # backfill lần đầu: 730 ngày
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from .services.acm_sync import run_sync_once

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("awing.sync_acm")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Đồng bộ ACM -> App DB 1 lần rồi thoát."
    )
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Số ngày gần nhất cần sync (mặc định theo ACM_SYNC_DAYS; "
        "backfill lần đầu: --days 730).",
    )
    args = parser.parse_args(argv)
    result = asyncio.run(run_sync_once(days=args.days))
    logger.info("ACM sync: %s", result)
    return 0 if result["status"] in ("ok", "partial", "skipped") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
