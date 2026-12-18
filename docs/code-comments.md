# Quy ước comment (BE inventory)

Giống [agentic_runtime](https://github.com/win95/agentic_runtime): docstring **1 dòng**; helper single-call → `Gọi từ: path::caller`.

```bash
.venv/bin/python scripts/comment_audit.py
.venv/bin/python scripts/comment_apply.py reports/comment-audit-$(date +%F).json
```

Scan mặc định: `app/`, `scripts/`, `db/` (bỏ `tests/`).