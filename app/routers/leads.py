"""Lead form R1-2 (LEAD-01) + Contact Us + Newsletter."""

import datetime
import hashlib
import json
import logging
import secrets

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from .. import accounts_service, crm, email, otp, rate_limit
from ..core import config
from ..core.errors import error_response as _error
from ..dependencies.auth import check_lead_token, get_session
from ..dependencies.rate_limit import check_rate_limit
from ..repositories import consents as consents_repo
from ..repositories import contacts as contacts_repo
from ..repositories import leads as leads_repo
from ..repositories import newsletter as newsletter_repo
from ..schemas import (
    ContactPayload,
    LeadPayload,
    LeadProfilePayload,
    NewsletterPayload,
    OtpVerifyPayload,
)
from ..tokens import issue_lead_token

logger = logging.getLogger("awing.backend.leads")

router = APIRouter()

# Tối đa 5 mã OTP/ngày/lead (kể cả mã đầu tiên).
MAX_RESENDS_PER_DAY = 5


async def _log_consents(
    session: AsyncSession,
    lead_id: int,
    contact: bool,
    marketing: bool,
    email: str | None = None,
) -> None:
    for purpose, granted in (("contact", contact), ("marketing", marketing)):
        await consents_repo.insert_lead_consent(session, lead_id, purpose, granted)
    # R2-3: từ R2, mọi ghi consent mới (cả lead lẫn user) vào bảng consents
    # hợp nhất (key email) — trạng thái đồng ý của một người là một.
    if email:
        for purpose, granted in (("contact", contact), ("marketing", marketing)):
            await consents_repo.insert(session, email, purpose, granted, source="lead_form")


@router.post("/api/leads", status_code=201)
async def post_lead(
    payload: LeadPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    # BE 40c fix (M6): email đã xoá tài khoản thì từ chối ngay — không
    # tạo lead mới, không đẩy CRM, không ghi consents.
    # Xoá là cuối cùng (NĐ 13); kiểm tra trước cả rate limit.
    if await accounts_service.is_email_deleted(session, payload.email):
        return _error(
            403,
            "EMAIL_DELETED",
            "Email này đã xoá tài khoản, không tạo lead mới được.",
        )
    # Giới hạn theo email (xem app/rate_limit.py): sau BFF mọi request đều
    # qua proxy Next.js nên giới hạn theo IP thành giới hạn chung toàn site.
    if resp := await check_rate_limit(
        rate_limit.email_key(payload.email), config.LEAD_RATE_LIMIT_PER_MINUTE
    ):
        return resp
    # Chống spam thay Turnstile (tran 2026-12-17): thêm giới hạn theo IP
    # (BFF forward x-forwarded-for; client_ip chỉ tin XFF từ proxy tin cậy)
    # để đổi email không né được giới hạn theo email ở trên.
    if resp := await check_rate_limit(
        "lead:" + rate_limit.ip_key(request), config.LEAD_IP_RATE_LIMIT_PER_MINUTE
    ):
        return resp
    # Honeypot: trường ẩn `website` người thật không điền; bot điền thì
    # trả 201 giả, không ghi lead/CRM/email.
    if payload.website:
        logger.info("Lead honeypot triggered, dropped")
        return {"leadId": 0, "lead_id": 0, "otpSent": False}
    regions_json = json.dumps(payload.regions or [], ensure_ascii=False)
    industries_json = json.dumps(payload.industries or [], ensure_ascii=False)
    utm_json = json.dumps(payload.utm or {}, ensure_ascii=False)
    # Chống trùng: lead cũ chưa đẩy CRM trong 10 phút thì dùng lại.
    existing = await leads_repo.get_recent_unverified_by_email(session, payload.email)
    if existing:
        lead_id = existing["id"]
        await leads_repo.update_duplicate(
            session,
            lead_id,
            name=payload.name,
            phone=payload.phone,
            message=payload.message or "",
            company=payload.company,
            industry=payload.industry,
            industries=industries_json,
            brand=payload.brand,
            regions=regions_json,
            notes=payload.notes,
            consent_contact=payload.consentContact,
            consent_marketing=payload.consentMarketing,
            language=payload.language,
            market=payload.market,
            source=payload.source,
            utm=utm_json,
            turnstile_checked=False,
        )
    else:
        lead_id = await leads_repo.create(
            session,
            name=payload.name,
            email=payload.email,
            phone=payload.phone,
            message=payload.message or "",
            company=payload.company,
            industry=payload.industry,
            industries=industries_json,
            brand=payload.brand,
            regions=regions_json,
            notes=payload.notes,
            consent_contact=payload.consentContact,
            consent_marketing=payload.consentMarketing,
            language=payload.language,
            market=payload.market,
            source=payload.source,
            utm=utm_json,
            turnstile_checked=False,
        )
    await _log_consents(
        session,
        lead_id,
        payload.consentContact,
        payload.consentMarketing,
        payload.email,
    )
    # Service call: không còn cổng OTP (tran 2026-12-17) — ghi nhận xong
    # là đẩy CRM + email cảm ơn ngay; verified đánh dấu để không đẩy trùng.
    await leads_repo.mark_verified(session, lead_id)
    await session.commit()
    try:
        await crm.queue_lead_sync(
            session,
            lead_id,
            {
                "lead_id": lead_id,
                "name": payload.name,
                "email": payload.email,
                "phone": payload.phone,
                "company": payload.company,
                "industry": payload.industry,
                "industries": payload.industries or [],
                "brand": payload.brand,
                "regions": payload.regions or [],
                "notes": payload.notes,
                "language": payload.language,
                "market": payload.market,
                "source": payload.source,
                "utm": payload.utm or {},
            },
        )
    except Exception:
        logger.exception("Không đẩy được lead %s vào hàng đợi CRM", lead_id)
    try:
        email.send_lead_thank_you(payload.email, payload.name, payload.language)
    except Exception:
        logger.exception("Gửi email cảm ơn lead %s thất bại", lead_id)
    return {"leadId": lead_id, "lead_id": lead_id, "otpSent": False}


@router.post("/api/leads/{lead_id}/verify")
async def verify_lead(
    lead_id: int,
    payload: OtpVerifyPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    lead = await leads_repo.get_by_id(session, lead_id)
    if lead is None:
        return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy lead này.")
    # BE 40c fix (M6): email đã xoá thì từ chối TRƯỚC khi kiểm tra OTP —
    # không cấp lead token, không chạy pipeline, không đẩy CRM. Kiểm tra
    # cả theo sub đã convert: sau DELETE, lead row bị ẩn danh hoá (email
    # thành deleted-…@anonymized.local) nên check theo email không còn
    # khớp, nhưng tombstone vẫn giữ keycloak_sub.
    if await accounts_service.is_email_deleted(
        session, lead["email"]
    ) or (
        lead["converted_keycloak_sub"]
        and await accounts_service.is_sub_deleted(session, lead["converted_keycloak_sub"])
    ):
        return _error(
            403,
            "EMAIL_DELETED",
            "Email này đã xoá tài khoản, không xác thực được.",
        )
    # Giới hạn đoán mã OTP 5/phút/lead (như các endpoint auth khác) —
    # lead_id tăng dần nên không giới hạn theo IP/email; OTP tự thân
    # cũng khoá sau nhiều lần sai, đây là lớp HTTP chặn trước.
    if resp := await check_rate_limit(
        f"otp-verify:lead:{lead_id}",
        config.LOGIN_RATE_LIMIT_PER_MINUTE,
        message="Thử quá nhanh, thử lại sau 1 phút.",
    ):
        return resp
    # Không có đường tắt cho lead đã xác thực: cấp token mới vẫn phải qua
    # OTP hợp lệ (mã gửi tới email của lead). Trước đây nhánh verified
    # trả token ngay không cần mã — lead ID tăng dần đoán được nên bất kỳ
    # ai cũng lấy được token của lead đã xác thực khác rồi PATCH hồ sơ
    # của họ. Lead đã xác thực mà mất token thì dùng /resend để nhận mã
    # mới (resend cho phép lead đã xác thực) rồi verify lại như thường.
    was_verified = bool(lead["verified"])
    status, attempts_left = await otp.verify_otp(session, lead_id, payload.code)
    if status == "wrong":
        return _error(
            400,
            "OTP_WRONG",
            "Mã chưa đúng.",
            {"attemptsLeft": attempts_left},
        )
    if status == "expired":
        return _error(400, "OTP_EXPIRED", "Mã đã hết hạn. Gửi lại mã mới.")
    if status == "not_found":
        return _error(400, "OTP_NOT_FOUND", "Chưa có mã nào được gửi. Gửi lại mã mới.")
    if status == "locked":
        return _error(
            429, "OTP_LOCKED", "Nhập sai quá nhiều lần. Gửi lại mã mới."
        )
    # Chỉ ghi nhận xác thực + đưa vào CRM ở lần chuyển từ chưa xác thực
    # sang đã xác thực. Lead đã xác thực verify lại (để cấp token mới)
    # thì không ghi CRM lần nữa.
    if not was_verified:
        await leads_repo.mark_verified(session, lead_id)
        # Commit ở đây là có chủ đích (ngoại lệ D-3): cờ verified phải
        # persist ngay cả khi queue_lead_sync() dưới đây lỗi (lỗi đó chỉ
        # được log, verify vẫn trả 200 như code cũ đã commit trước khi
        # queue). Bỏ commit này thì lỗi CRM sẽ làm mất cờ verified.
        await session.commit()
        # Chỉ lead đã xác thực mới vào CRM (BE 14). Đẩy vào hàng đợi lỗi
        # thì chỉ ghi log — lead đã xác thực rồi, không được trả 500 giả.
        try:
            await crm.queue_lead_sync(
                session,
                lead_id,
                {
                    "lead_id": lead_id,
                    "name": lead["name"],
                    "email": lead["email"],
                    "phone": lead["phone"],
                    "company": lead["company"],
                    "industry": lead["industry"],
                    "industries": json.loads(lead.get("industries") or "[]")
                    or ([lead["industry"]] if lead["industry"] else []),
                    "brand": lead["brand"],
                    "regions": json.loads(lead["regions"] or "[]"),
                    "notes": lead["notes"],
                    "language": lead["language"],
                    "market": lead["market"],
                    "source": lead["source"],
                    "utm": json.loads(lead["utm"] or "{}"),
                },
            )
        except Exception:
            logger.exception("Không đẩy được lead %s vào hàng đợi CRM", lead_id)
        # Email cảm ơn sau xác thực (fail-open: lỗi mail không làm verify fail).
        try:
            email.send_lead_thank_you(
                lead["email"], lead["name"], lead["language"] or "vi"
            )
        except Exception:
            logger.exception("Gửi email cảm ơn lead %s thất bại", lead_id)
    # BE 40c fix (M2): pipeline chạy khi lead CHƯA convert, KHÔNG phụ
    # thuộc was_verified — Keycloak chết đúng lần verify đầu thì lead đã
    # verified-nhưng-chưa-convert; re-verify (OTP mới) chạy lại pipeline
    # và tạo tài khoản. run_account_pipeline tự early-return khi đã
    # convert nên verify lại của lead đã convert không chạy nữa.
    if lead["converted_keycloak_sub"] is None:
        # BE 40b: pipeline tạo tài khoản tự động — chạy sau khi lead xác
        # thực xong (đã chứng minh sở hữu email). Lỗi pipeline KHÔNG làm
        # verify fail: hàm tự log + trả None, và đây bọc thêm try/except.
        try:
            await accounts_service.run_account_pipeline(session, lead_id)
        except Exception:
            logger.exception("Pipeline tạo tài khoản cho lead %s thất bại", lead_id)
    return {"verified": True, "leadToken": issue_lead_token(lead_id)}


@router.post("/api/leads/{lead_id}/resend")
async def resend_lead_otp(
    lead_id: int,
    session: AsyncSession = Depends(get_session),
):
    lead = await leads_repo.get_by_id(session, lead_id)
    if lead is None:
        return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy lead này.")
    # Lead đã xác thực vẫn được gửi mã mới: đó là cách duy nhất để cấp
    # lại token khi token cũ hết hạn (verify luôn yêu cầu OTP hợp lệ).
    # Cooldown 60s + tối đa 5 mã/ngày vẫn áp dụng như lead chưa xác thực.
    last = await otp.last_otp_created_at(session, lead_id)
    if last is not None:
        elapsed = (
            datetime.datetime.now(datetime.UTC) - last
        ).total_seconds()
        if elapsed < config.OTP_RESEND_COOLDOWN_SECONDS:
            return _error(
                429,
                "RESEND_COOLDOWN",
                "Gửi lại quá nhanh, chờ thêm một lúc.",
                {
                    "retryAfter": int(
                        config.OTP_RESEND_COOLDOWN_SECONDS - elapsed
                    )
                },
            )
    if await otp.otp_count_today(session, lead_id) >= MAX_RESENDS_PER_DAY:
        return _error(429, "RESEND_LIMIT", "Đã gửi tối đa 5 mã hôm nay.")
    code = await otp.create_otp(session, lead_id)
    email.send_otp_email(lead["email"], code, lead["language"] or "vi")
    return {"sent": True}


@router.patch("/api/leads/{lead_id}")
async def patch_lead(
    lead_id: int,
    payload: LeadProfilePayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    if not check_lead_token(request, lead_id):
        return _error(401, "LEAD_TOKEN_INVALID", "Token lead không hợp lệ.")
    lead = await leads_repo.get_by_id(session, lead_id)
    if lead is None:
        return _error(404, "LEAD_NOT_FOUND", "Không tìm thấy lead này.")
    # R2-3 (BE 40; BE 40c: link bằng Keycloak sub): lead đã chuyển thành
    # tài khoản thì không PATCH lead nữa — sửa hồ sơ ở PATCH /v1/me
    # (Keycloak attributes là nguồn thật, lead là mirror).
    if lead["converted_keycloak_sub"] is not None:
        return _error(
            409,
            "LEAD_CONVERTED",
            "Lead này đã chuyển thành tài khoản, sửa hồ sơ ở /v1/me.",
        )
    updates: dict[str, object] = {}
    if payload.industry is not None:
        updates["industry"] = payload.industry
    if payload.industries is not None:
        updates["industries"] = json.dumps(payload.industries, ensure_ascii=False)
    if payload.brand is not None:
        updates["brand"] = payload.brand
    if payload.regions is not None:
        updates["regions"] = json.dumps(payload.regions, ensure_ascii=False)
    if payload.notes is not None:
        updates["notes"] = payload.notes
    if payload.consentMarketing is not None:
        updates["consent_marketing"] = 1 if payload.consentMarketing else 0
    if updates:
        # PATCH động qua Core update + whitelist cột (D-10) trong repo.
        await leads_repo.patch(session, lead_id, updates)
    if payload.consentMarketing is not None:
        await consents_repo.insert_lead_consent(
            session, lead_id, "marketing", payload.consentMarketing
        )
    # Commit ở đây là có chủ đích (ngoại lệ D-3): handler này không gọi
    # service nào commit sau đó (repo không commit) nên router giữ
    # transaction boundary; trích service là follow-up sau Phase 1.
    await session.commit()
    return {"ok": True}


@router.post("/api/contact", status_code=201)
async def post_contact(
    payload: ContactPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    if resp := await check_rate_limit(
        rate_limit.email_key(payload.email), config.CONTACT_RATE_LIMIT_PER_MINUTE
    ):
        return resp
    await contacts_repo.create(
        session,
        type=payload.type,
        name=payload.name,
        email=payload.email,
        phone=payload.phone,
        message=payload.message,
    )
    # Commit ở đây là có chủ đích (ngoại lệ D-3): không service nào
    # commit sau đó (repo không commit) — xem ghi chú ở patch_lead.
    await session.commit()
    return {"ok": True}


@router.post("/api/newsletter", status_code=202)
async def post_newsletter(
    payload: NewsletterPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    if resp := await check_rate_limit(
        rate_limit.email_key(payload.email), config.NEWSLETTER_RATE_LIMIT_PER_MINUTE
    ):
        return resp
    # BE 17 — double opt-in: email mới / đang chờ đều nhận link xác nhận
    # (token chỉ lưu dạng hash, hết hạn sau 7 ngày); đã xác nhận rồi thì
    # không gửi lại. Xác nhận qua GET /api/newsletter/confirm?token=...
    row = await newsletter_repo.get_by_email(session, payload.email)
    if row is not None and row["status"] == "confirmed":
        return {"subscribed": True, "confirmed": True}
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    if row is None:
        await newsletter_repo.create_pending(
            session, payload.email, payload.locale, token_hash
        )
    else:
        await newsletter_repo.refresh_token(
            session, row["id"], payload.locale, token_hash
        )
    # Commit ở đây là có chủ đích (ngoại lệ D-3): không service nào
    # commit sau đó (repo không commit) — xem ghi chú ở patch_lead.
    await session.commit()
    email.send_newsletter_confirm(payload.email, token, payload.locale)
    return {"subscribed": True, "confirmed": False}
