"""Envelope lỗi thống nhất + handlers tập trung (wave 1A, plan §2 D-5).

``error_response()`` thay 7 bản ``_error()`` rải rác (routers/accounts,
activation, auth_keycloak, leads, me, registrations + data_api/router);
các file đó giờ import nó dưới tên ``_error`` nên mọi call site giữ nguyên.

Handlers ``RequestValidationError`` → 422 và ``ParamValidationError`` →
400 (kèm handler ``Exception`` → 500 vẫn nằm ở ``main.py``) gom về đây
và đăng ký qua ``register_exception_handlers(app)`` — giữ nguyên thứ tự
ưu tiên FastAPI/Starlette (handler của class cụ thể hơn thắng ``Exception``)
và phạm vi path ``/v1`` hoặc ``/api`` cho 422 như cũ.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .constants import VALIDATION_ERROR_PATH_PREFIXES
from .exceptions import ParamValidationError


def error_response(
    status: int,
    code: str,
    message: str,
    details: dict[str, object] | None = None,
) -> JSONResponse:
    """Envelope lỗi thống nhất: ``{"error": {"code", "message", "details"?}}``."""
    body: dict[str, object] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return JSONResponse(status_code=status, content={"error": body})


def _validation_fields(exc: RequestValidationError) -> list[dict[str, str]]:
    """Trích field + reason — không echo raw input (tránh leak / key cache)."""
    out: list[dict[str, str]] = []
    for err in exc.errors():
        loc = [str(x) for x in err.get("loc", ()) if x not in ("body", "query")]
        out.append({
            "field": ".".join(loc) if loc else "request",
            "reason": str(err.get("type", "value_error")),
        })
    return out


async def handle_request_validation(
    request: Request, exc: RequestValidationError,
) -> JSONResponse:
    if not request.url.path.startswith(VALIDATION_ERROR_PATH_PREFIXES):
        return await request_validation_exception_handler(request, exc)
    return error_response(
        422,
        "VALIDATION_ERROR",
        "Tham số không hợp lệ.",
        {"fields": _validation_fields(exc)},
    )


async def handle_param_validation(
    _request: Request, exc: ParamValidationError,
) -> JSONResponse:
    return error_response(400, exc.code, exc.message)


def register_exception_handlers(app: FastAPI) -> None:
    """Gắn handler lỗi validation vào FastAPI app (APIRouter không có exception_handler)."""
    app.add_exception_handler(RequestValidationError, handle_request_validation)
    app.add_exception_handler(ParamValidationError, handle_param_validation)
