"""Schema Pydantic — nguồn sự thật cho kiểu dữ liệu (Plan §6).

FastAPI tự sinh OpenAPI từ các schema này; Frontend sinh kiểu TypeScript
từ OpenAPI đó. Mọi con số đều nullable: chưa có dữ liệu thì trả null để
Frontend hiện "—" / trạng thái rỗng, không tự điền số thay thế.

Tổ chức theo miền (wave 3B, D-6): chung / lead / tài khoản-auth / me /
nội dung-tương tác / data API. Chỉ document — KHÔNG wire response_model
ở Phase 1 (tier-conditional keys như snapshot `views`).
"""


from pydantic import BaseModel, ConfigDict, Field

# --- Chung -----------------------------------------------------------------


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


# --- Lead ------------------------------------------------------------------


class LeadPayload(BaseModel):
    # Lead form R1-2 (LEAD-01, Docs §6.2; BE 11): bắt buộc họ tên / công ty /
    # email / SĐT E.164 / đồng ý liên hệ; tùy chọn ngành / thương hiệu /
    # khu vực / ghi chú; đồng ý nhận tin; token Turnstile (null khi giả lập);
    # UTM + nguồn + ngôn ngữ + thị trường (trường ẩn).
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=200)
    phone: str = Field(pattern=r"^\+[1-9]\d{7,14}$", max_length=20)
    company: str = Field(min_length=1, max_length=200)
    industry: str | None = Field(default=None, max_length=100)
    brand: str | None = Field(default=None, max_length=200)
    regions: list[str] | None = None
    notes: str | None = Field(default=None, max_length=5000)
    message: str | None = Field(default=None, max_length=5000)
    consentContact: bool
    consentMarketing: bool = False
    turnstileToken: str | None = None
    utm: dict[str, str] | None = None
    source: str | None = Field(default=None, max_length=100)
    language: str = "vi"
    market: str = "vn"


class LeadSubmitResponse(BaseModel):
    leadId: int
    otpSent: bool


class OtpVerifyPayload(BaseModel):
    code: str = Field(pattern=r"^\d{6}$")


class OtpVerifyResponse(BaseModel):
    verified: bool
    leadToken: str


class LeadProfilePayload(BaseModel):
    # Bổ sung hồ sơ sau xác thực (FE 21): chỉ cập nhật trường nào gửi lên.
    industry: str | None = Field(default=None, max_length=100)
    brand: str | None = Field(default=None, max_length=200)
    regions: list[str] | None = None
    notes: str | None = Field(default=None, max_length=5000)
    consentMarketing: bool | None = None


# --- Tài khoản / auth -------------------------------------------------------


class AccountCreatePayload(BaseModel):
    # Đăng ký tài khoản từ lead đã xác thực (BE 40, ACC-01; BE 40c:
    # tài khoản nằm ở Keycloak). Lead token (Bearer) đã chứng minh sở
    # hữu email qua OTP nên email lấy từ lead — body chỉ có thêm:
    # - password: đặt mật khẩu cho tài khoản Keycloak mới — gửi qua
    #   Admin API (không hash ở BE nữa). Không gửi password thì tạo tài
    #   khoản Keycloak chưa đặt mật khẩu (đăng nhập mật khẩu trả 401
    #   INVALID_CREDENTIALS cho tới khi đặt mật khẩu qua link kích hoạt).
    # - email: email muốn đăng ký (FE điền sẵn từ lead). Khác email của
    #   lead mà email đó đã có tài khoản → 409 ACCOUNT_EXISTS; khác mà
    #   chưa có tài khoản → 400 EMAIL_MISMATCH (không đăng ký hộ email
    #   chưa xác thực OTP).
    password: str | None = Field(default=None, min_length=8, max_length=200)
    email: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, max_length=200)


class LoginPayload(BaseModel):
    # Đăng nhập bằng mật khẩu (BE 39; BE 40c: BE kiểm tra bằng direct
    # grant sang Keycloak, không hash ở BE): sai mật khẩu / không có tài
    # khoản / chưa đặt mật khẩu đều → 401 INVALID_CREDENTIALS (không lộ
    # user tồn tại hay không).
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=200)
    password: str = Field(min_length=1, max_length=200)


class ActivatePayload(BaseModel):
    # Kích hoạt tài khoản + đặt mật khẩu mới (BE 40b, pipeline lead →
    # tài khoản): token lấy từ link trong email kích hoạt; mật khẩu mới
    # tối thiểu 8 ký tự (ngắn hơn → 422 của Pydantic).
    token: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class EmailOnlyPayload(BaseModel):
    # Gửi lại kích hoạt / quên mật khẩu (M4): chỉ cần email. Không tồn
    # tại hoặc đã kích hoạt rồi → vẫn 200 generic (không lộ user có tồn
    # tại không); rate limit 5/phút/email.
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=200)


# --- Me ---------------------------------------------------------------------


class MePatchPayload(BaseModel):
    # Sửa hồ sơ tài khoản (BE 42): chỉ cập nhật trường nào gửi lên.
    # Mirror sang lead đã link + queue CRM update (kiến trúc P4).
    # Quyền mở khoá CHỈ TÍCH LUỸ (bản đề xuất chờ duyệt): thêm ngành/khu
    # vực mới thì seed grant mới, không thu hồi grant cũ.
    name: str | None = Field(default=None, max_length=200)
    phone: str | None = Field(default=None, max_length=20)
    company: str | None = Field(default=None, max_length=200)
    industry: str | None = Field(default=None, max_length=100)
    brand: str | None = Field(default=None, max_length=200)
    regions: list[str] | None = None
    notes: str | None = Field(default=None, max_length=5000)
    consentMarketing: bool | None = None


class SavedViewCreatePayload(BaseModel):
    # Lưu view Data (BE 41): tên + bộ lọc (dict JSON tự do — thời gian,
    # khu vực, loại địa điểm, chỉ số...).
    name: str | None = Field(default=None, max_length=200)
    filters: dict = Field(default_factory=dict)


# --- Nội dung / tương tác ----------------------------------------------------


class NewsletterPayload(BaseModel):
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=200)
    locale: str = "vi"


class EventRegistrationPayload(BaseModel):
    # Đăng ký sự kiện (BE 15, EVT-02): sự kiện nằm ở Strapi nên chỉ cần
    # slug; title + start/end do FE gửi kèm (hiện trên trang chi tiết) để
    # làm email xác nhận + file .ics.
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$", max_length=200)
    phone: str | None = Field(default=None, max_length=20)
    eventTitle: str | None = Field(default=None, max_length=300)
    startDate: str | None = Field(default=None, max_length=50)
    endDate: str | None = Field(default=None, max_length=50)
    locale: str = "vi"
    consent: bool = False


class EventRegistrationResponse(BaseModel):
    registrationId: int
    registered: bool
    duplicate: bool = False


class JobApplicationResponse(BaseModel):
    applicationId: int
    received: bool


class ContactPayload(BaseModel):
    type: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(min_length=1, max_length=200)
    phone: str = Field(min_length=1, max_length=50)
    message: str = Field(min_length=1, max_length=5000)


class StrapiWebhookPayload(BaseModel):
    event: str
    model: str | None = None
    entry: dict | None = None


# --- Data API (/v1) ----------------------------------------------------------


class ExportRequest(BaseModel):
    # Body POST /v1/exports — dời từ data_api/router.py (wave 3B, D-6),
    # giữ nguyên field + giá trị mặc định. Không có Field validation nào:
    # mọi giá trị validate lại bằng normalize_* trong handler.
    model_config = ConfigDict(populate_by_name=True)

    format: str = "xlsx"
    kind: str = "data"
    metric: str = "connections"
    view: str = "breakdown"
    by: str = "venue_type"
    split_by: str | None = None
    from_: str | None = Field(default=None, alias="from")
    to: str | None = None
    region: str | None = None
    province: str | None = None
    venue_type: str | None = None
    granularity: str = "day"
    email: str | None = None
