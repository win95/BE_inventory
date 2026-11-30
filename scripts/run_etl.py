"""Chạy ETL mô phỏng bằng tay (BE 27-30).

Cách dùng:
    JWT_SECRET=<secret> python scripts/run_etl.py [--db /tmp/test.db] [--days 365] [--date YYYY-MM-DD]
    JWT_SECRET=<secret> python scripts/run_etl.py status

- Không có --db thì dùng DATABASE_PATH trong .env (mặc định ./awing.db).
- --date: ngày chạy giả định (mặc định hôm nay, Asia/Ho_Chi_Minh).
- Lệnh `status` in trạng thái ETL gần nhất + đối soát, không chạy ETL.
"""

import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config as cfg  # noqa: E402
from app import db  # noqa: E402


def _parse_args(argv: list[str]):
    db_path = None
    days = None
    date = None
    cmd = "run"
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--db="):
            db_path = a.split("=", 1)[1]
        elif a == "--db" and i + 1 < len(argv):
            i += 1
            db_path = argv[i]
        elif a.startswith("--days="):
            days = int(a.split("=", 1)[1])
        elif a == "--days" and i + 1 < len(argv):
            i += 1
            days = int(argv[i])
        elif a.startswith("--date="):
            date = datetime.date.fromisoformat(a.split("=", 1)[1])
        elif a == "--date" and i + 1 < len(argv):
            i += 1
            date = datetime.date.fromisoformat(argv[i])
        elif a in ("run", "status"):
            cmd = a
        i += 1
    return cmd, db_path, days, date


def main() -> None:
    cmd, db_path, days, date = _parse_args(sys.argv[1:])
    if db_path:
        cfg.DATABASE_PATH = db_path
    db.init_db()
    from app.data_api import etl

    if cmd == "status":
        conn = db.connect()
        try:
            print(json.dumps(etl.etl_status(conn), ensure_ascii=False, indent=2))
        finally:
            conn.close()
        return
    conn = db.connect()
    try:
        result = etl.run_etl(conn, run_date=date, history_days=days)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
