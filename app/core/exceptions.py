"""Exception nghiệp vụ tập trung (wave 1A, plan §2 D-5)."""

from __future__ import annotations


class AppError(Exception):
    """Base cho mọi lỗi nghiệp vụ có mã lỗi API (status HTTP + code)."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


class ParamValidationError(AppError):
    """Tham số client không hợp lệ — router trả 400 (envelope {error: ...})."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(400, code, message)
        self.code = code
        self.message = message


class InvalidTokenError(AppError):
    """Token sai/hết hạn/thiếu claim — 401 INVALID_TOKEN."""

    def __init__(self, message: str = "Token không hợp lệ.") -> None:
        super().__init__(401, "INVALID_TOKEN", message)


class ForbiddenError(AppError):
    """Tầng không được xem/chia theo chiều này — 403 FORBIDDEN."""

    def __init__(self, message: str) -> None:
        super().__init__(403, "FORBIDDEN", message)


class _Unauthorized(AppError):
    """401 nội bộ của router /v1 — đổi từ InvalidTokenError để handler bắt riêng."""

    def __init__(self, message: str) -> None:
        super().__init__(401, "INVALID_TOKEN", message)


class NoDataError(AppError):
    """Chưa có dữ liệu tổng hợp trong DB — 503 DATA_NOT_READY."""

    def __init__(self, message: str) -> None:
        super().__init__(503, "DATA_NOT_READY", message)


class QuotaError(AppError):
    """Vượt hạn mức xuất file/ngày — 429 EXPORT_QUOTA."""

    def __init__(self, message: str) -> None:
        super().__init__(429, "EXPORT_QUOTA", message)


class ConversionError(AppError):
    """Lỗi chuyển đổi lead → tài khoản, có mã lỗi API: endpoint bắt và trả đúng status/code."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(status, code, message)


class ActivationTokenError(AppError):
    """Lỗi tra token kích hoạt: endpoint bắt và trả đúng status/code."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(status, code, message)


class KeycloakUnavailable(AppError):
    """Keycloak chưa cấu hình hoặc không gọi được — router trả 503."""

    def __init__(self, message: str) -> None:
        super().__init__(503, "KEYCLOAK_UNAVAILABLE", message)


class KeycloakConflict(AppError):
    """Tạo user trùng (409) — caller tự xử lý (thường là link, không tạo)."""

    def __init__(self, message: str) -> None:
        super().__init__(409, "KEYCLOAK_CONFLICT", message)


class KeycloakValidationError(AppError):
    """Keycloak từ chối dữ liệu (400 — vd mật khẩu vi phạm passwordPolicy"""

    def __init__(self, message: str) -> None:
        super().__init__(400, "KEYCLOAK_VALIDATION", message)


def invalid_param(message: str) -> AppError:
    """AppError 400 INVALID_PARAM — thay cho ``raise ValueError`` làm lỗi"""
    return AppError(400, "INVALID_PARAM", message)
