"""Exception nghiệp vụ tập trung (wave 1A, plan §2 D-5).

Một base duy nhất ``AppError(status, code, message, details=None)``; mọi
exception nghiệp vụ hiện có kế thừa nó. Status/code/message của từng class
giữ nguyên theo bảng error code §2.3 phase0-sync-exceptions-config.md —
không đổi 1 giá trị nào.

Trạng thái dời (wave 1A chỉ đụng file trong phạm vi của nó):
- Đã dời thật (định nghĩa gốc thay bằng import từ đây): ``InvalidTokenError``,
  ``ForbiddenError`` (từ ``data_api/tiers.py``), ``_Unauthorized`` (từ
  ``data_api/router.py``).
- Đã định nghĩa ở đây, chờ wave chủ quản đổi định nghĩa gốc thành re-export:
  ``ParamValidationError`` (wave 2B, ``data_api/params.py``),
  ``NoDataError`` (wave 2B, ``data_api/queries.py``), ``QuotaError``
  (wave 2B, ``data_api/exports.py``), ``ConversionError`` /
  ``ActivationTokenError`` (wave 2A, ``accounts_service.py``),
  ``KeycloakUnavailable`` / ``KeycloakConflict`` /
  ``KeycloakValidationError`` (wave 2A, ``keycloak_admin.py``).
  Cho tới lúc đó, code cũ vẫn raise/bắt class gốc ở file cũ — không có
  2 định nghĩa nào cùng được raise (class ở đây chưa ai import ngoài
  3 class đã dời).
"""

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
    """Tham số client không hợp lệ — router trả 400 (envelope {error: ...}).

    Giữ nguyên chữ ký gốc ``(code, message)``; status luôn 400.
    """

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
    """Tạo user trùng (409) — caller tự xử lý (thường là link, không tạo).

    Code ``KEYCLOAK_CONFLICT`` chỉ dùng nội bộ, không bao giờ map thành
    response HTTP (không có trong bảng error code §2.3).
    """

    def __init__(self, message: str) -> None:
        super().__init__(409, "KEYCLOAK_CONFLICT", message)


class KeycloakValidationError(AppError):
    """Keycloak từ chối dữ liệu (400 — vd mật khẩu vi phạm passwordPolicy
    của realm): lỗi phía dữ liệu gửi lên, router trả 400 chứ không phải
    503 (BE 40c fix Minor 7).

    Giữ nguyên hành vi cũ: router trả ``str(exc)`` làm message, tức
    message lỗi Keycloak (gồm detail ``errorMessage``/``error`` nếu có)
    được đưa thẳng vào response.
    """

    def __init__(self, message: str) -> None:
        super().__init__(400, "KEYCLOAK_VALIDATION", message)


def invalid_param(message: str) -> AppError:
    """AppError 400 INVALID_PARAM — thay cho ``raise ValueError`` làm lỗi
    nghiệp vụ ở queries/hexes/registrations (wave 2B/3A đổi tại điểm raise;
    wave 1A chưa đụng các file đó nên router vẫn bắt ``ValueError`` → 400
    như cũ cho tới lúc đó)."""
    return AppError(400, "INVALID_PARAM", message)
