"""Package routers/me — tách từ routers/me.py 932 dòng (wave 3B).

Giữ nguyên 12 route + thứ tự đăng ký như file cũ để `main.py` không đổi
import (`from .routers import me` rồi `app.include_router(me.router)`):
profile (GET/PATCH /v1/me) -> views -> history -> documents -> activity
(registrations/applications/newsletter) -> export -> delete.
"""

from fastapi import APIRouter

from . import activity, delete, documents, export, history, profile, views

router = APIRouter()
router.include_router(profile.router)
router.include_router(views.router)
router.include_router(history.router)
router.include_router(documents.router)
router.include_router(activity.router)
router.include_router(export.router)
router.include_router(delete.router)

__all__ = ["router"]
