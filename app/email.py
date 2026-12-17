"""Gửi email (BE 13) — "fake" ghi log (mặc định); "smtp" gửi thật qua Lark Mail SMTP."""

import logging
import smtplib
from email.message import EmailMessage

from .core import config

logger = logging.getLogger("awing.email")

# Timeout mỗi lần gọi SMTP (tránh request treo khi Lark Mail không phản hồi).
_SMTP_TIMEOUT_SECONDS = 30


def _send_smtp(to: str, subject: str, body: str) -> bool:
    # Service call: gửi thật qua Lark Mail SMTP — không log body/token.
    if not config.SMTP_USER or not config.SMTP_PASSWORD:
        logger.error(
            "SMTP chưa cấu hình SMTP_USER/SMTP_PASSWORD — không gửi được email tới %s",
            to,
        )
        return False
    msg = EmailMessage()
    msg["From"] = config.EMAIL_FROM
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        if config.SMTP_USE_SSL:
            server = smtplib.SMTP_SSL(
                config.SMTP_HOST, config.SMTP_PORT, timeout=_SMTP_TIMEOUT_SECONDS
            )
        else:
            server = smtplib.SMTP(
                config.SMTP_HOST, config.SMTP_PORT, timeout=_SMTP_TIMEOUT_SECONDS
            )
            server.starttls()
        with server:
            server.login(config.SMTP_USER, config.SMTP_PASSWORD)
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        logger.error("Gửi email SMTP tới %s thất bại: %s", to, exc.__class__.__name__)
        return False
    logger.info("Đã gửi email SMTP tới %s subject=%s", to, subject)
    return True


def _send(to: str, subject: str, body: str) -> bool:
    # QUY TẮC LOG MẬT KHẨU (BE 40c fix Minor 14 — audit 30/11/2026):
    # mật khẩu thô (OTP / mật khẩu tạm thời / mật khẩu mới) CHỈ xuất
    # hiện trong log ở nhánh fake bên dưới — body email giả lập cần nó
    # để kiểm thử end-to-end khi chưa có email thật. KHÔNG log mật khẩu
    # ở bất kỳ logger.info/warning/error nào khác trong app/ (đã grep:
    # chỉ _send này nhận body chứa mật khẩu; pipeline/login/activation
    # chỉ log email/sub, không log password).
    # TODO (khi chốt SES — quyết định #4, BE 13): thay thân hàm này bằng
    # client SES thật; nhánh provider thật BÊN DƯỚI không được log body
    # (chỉ log to/subject + message-id) — nếu ai đó thêm logger.info
    # body ở nhánh thật thì mật khẩu sẽ rò vào log production.
    if config.EMAIL_PROVIDER == "fake":
        logger.info(
            "[FAKE EMAIL] from=%s to=%s subject=%s\n%s",
            config.EMAIL_FROM,
            to,
            subject,
            body,
        )
        return True
    if config.EMAIL_PROVIDER == "smtp":
        # Provider thật (Lark Mail): gửi qua SMTP, không log body (xem _send_smtp).
        return _send_smtp(to, subject, body)
    # Nhánh provider thật: KHÔNG log body (body có thể chứa mật khẩu) —
    # chỉ báo lỗi cấu hình, không lộ nội dung email.
    logger.error(
        "Email provider '%s' chưa được cài đặt — xem BE 13 (quyết định #4)",
        config.EMAIL_PROVIDER,
    )
    return False


def send_otp_email(to: str, code: str, locale: str = "vi") -> bool:
    if locale == "en":
        subject = "Your AWING verification code"
        body = (
            f"Your AWING verification code is: {code}\n"
            f"It expires in {config.OTP_TTL_MINUTES} minutes. "
            "If you didn't request this, ignore this email."
        )
    else:
        subject = "Mã xác thực AWING của bạn"
        body = (
            f"Mã xác thực AWING của bạn là: {code}\n"
            f"Mã có hiệu lực {config.OTP_TTL_MINUTES} phút. "
            "Nếu bạn không yêu cầu mã này, cứ bỏ qua email."
        )
    return _send(to, subject, body)


def send_account_activation(to: str, password: str, activation_url: str, locale: str = "vi") -> bool:
    # Mật khẩu thô chỉ xuất hiện trong body của log fake email này (xem
    # quy tắc ở _send); provider thật không log body.
    if locale == "en":
        subject = "Your AWING account is ready — activate and set your password"
        body = (
            "Your AWING account has been created.\n"
            f"Temporary password: {password}\n"
            f"Open this link to activate your account and set a new password "
            f"(valid {config.ACTIVATION_LINK_TTL_DAYS} days):\n{activation_url}\n"
            "If you don't change it, you can keep signing in with the "
            "temporary password above.\n"
            "If you didn't request this, ignore this email."
        )
    else:
        subject = "Tài khoản AWING của bạn đã sẵn sàng — kích hoạt và đặt mật khẩu"
        body = (
            "Tài khoản AWING của bạn đã được tạo.\n"
            f"Mật khẩu tạm thời: {password}\n"
            f"Bấm vào liên kết sau để kích hoạt tài khoản và đặt mật khẩu mới "
            f"(hiệu lực {config.ACTIVATION_LINK_TTL_DAYS} ngày):\n{activation_url}\n"
            "Nếu bạn không đổi mật khẩu, vẫn đăng nhập được bằng mật khẩu "
            "tạm thời trên.\n"
            "Nếu bạn không yêu cầu, cứ bỏ qua email này."
        )
    return _send(to, subject, body)


def send_new_password(to: str, password: str, locale: str = "vi") -> bool:
    # Quên mật khẩu (M4): email chứa mật khẩu mới — user đăng nhập ngay
    # được, đổi lại sau qua link kích hoạt.
    if locale == "en":
        subject = "Your new AWING password"
        body = (
            "Your AWING password has been reset.\n"
            f"New password: {password}\n"
            "Sign in with this password, then change it from your account "
            "page (or via the activation link in your welcome email).\n"
            "If you didn't request this, contact AWING support."
        )
    else:
        subject = "Mật khẩu mới cho tài khoản AWING của bạn"
        body = (
            "Mật khẩu tài khoản AWING của bạn đã được đặt lại.\n"
            f"Mật khẩu mới: {password}\n"
            "Đăng nhập bằng mật khẩu này, rồi đổi lại trong trang tài khoản "
            "(hoặc qua link kích hoạt trong email chào mừng).\n"
            "Nếu bạn không yêu cầu, hãy liên hệ hỗ trợ AWING."
        )
    return _send(to, subject, body)


def send_export_email(to: str, link: str, fmt: str) -> bool:
    # R2-1 (BE 37): link tải file dữ liệu — gửi qua _send như các mail khác.
    subject = "File dữ liệu AWING của bạn đã sẵn sàng"
    body = (
        f"File dữ liệu AWING ({fmt.upper()}) của bạn đã sẵn sàng.\n"
        f"Tải tại: {link}\n"
        f"Link hết hạn sau {config.EXPORT_LINK_TTL_DAYS} ngày."
    )
    return _send(to, subject, body)


def send_newsletter_confirm(to: str, token: str, locale: str = "vi") -> bool:
    link = (
        f"{config.FRONTEND_URL}/{locale}/newsletter/confirm?token={token}"
    )
    if locale == "en":
        subject = "Confirm your AWING subscription"
        body = (
            "Thank you for subscribing to AWING updates.\n"
            f"Please confirm your email by opening this link (valid 7 days):\n{link}\n"
            "If you didn't request this, ignore this email."
        )
    else:
        subject = "Xác nhận đăng ký nhận tin AWING"
        body = (
            "Cảm ơn bạn đã đăng ký nhận tin từ AWING.\n"
            f"Bấm vào liên kết sau để xác nhận email (hiệu lực 7 ngày):\n{link}\n"
            "Nếu bạn không yêu cầu, cứ bỏ qua email này."
        )
    return _send(to, subject, body)


def send_event_confirmation(
    to: str,
    *,
    event_title: str,
    name: str,
    start: str | None,
    end: str | None,
    ics: str | None,
    locale: str = "vi",
) -> bool:
    if locale == "en":
        subject = f"You're registered: {event_title}"
        body = (
            f"Hi {name},\n\n"
            f"You're registered for “{event_title}”."
            + (f"\nTime: {start}" + (f" – {end}" if end else "") if start else "")
            + "\n\nSee you there — the AWING team."
        )
    else:
        subject = f"Bạn đã đăng ký: {event_title}"
        body = (
            f"Chào {name},\n\n"
            f"Bạn đã đăng ký tham gia “{event_title}”."
            + (f"\nThời gian: {start}" + (f" – {end}" if end else "") if start else "")
            + "\n\nHẹn gặp bạn — đội ngũ AWING."
        )
    if ics:
        # Chế độ giả lập: file .ics đi kèm nội dung log (provider thật sẽ
        # gửi dưới dạng attachment — xem ghi chú trong _send).
        body += "\n\n--- Lịch (.ics) ---\n" + ics
    return _send(to, subject, body)


def send_job_application_notice(
    to: str, *, job_slug: str, name: str, locale: str = "vi"
) -> bool:
    if locale == "en":
        subject = "We received your application"
        body = (
            f"Hi {name},\n\n"
            f"We received your application for the role “{job_slug}”. "
            "Our HR team will review it and get back to you.\n\n— AWING HR"
        )
    else:
        subject = "AWING đã nhận hồ sơ của bạn"
        body = (
            f"Chào {name},\n\n"
            f"AWING đã nhận hồ sơ ứng tuyển vị trí “{job_slug}” của bạn. "
            "Đội ngũ nhân sự sẽ xem xét và liên hệ lại.\n\n— HR AWING"
        )
    return _send(to, subject, body)


def send_lead_thank_you(to: str, name: str, locale: str = "vi") -> bool:
    # Service call: email cảm ơn sau khi lead xác thực OTP.
    if locale == "en":
        subject = "Thank you for contacting AWING"
        body = (
            f"Hi {name},\n\n"
            "Thank you for your interest in AWING. We have received your "
            "request and our team will contact you shortly.\n\n"
            "— The AWING team"
        )
    elif locale == "id":
        subject = "Terima kasih telah menghubungi AWING"
        body = (
            f"Halo {name},\n\n"
            "Terima kasih atas minat Anda pada AWING. Kami telah menerima "
            "permintaan Anda dan tim kami akan segera menghubungi Anda.\n\n"
            "— Tim AWING"
        )
    else:
        subject = "Cảm ơn bạn đã liên hệ AWING"
        body = (
            f"Chào {name},\n\n"
            "Cảm ơn bạn đã quan tâm tới AWING. Chúng tôi đã ghi nhận yêu cầu "
            "của bạn và đội ngũ AWING sẽ liên hệ lại trong thời gian sớm nhất.\n\n"
            "— Đội ngũ AWING"
        )
    return _send(to, subject, body)
