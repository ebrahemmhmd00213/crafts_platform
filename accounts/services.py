import random
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from twilio.rest import Client
from twilio.base.exceptions import TwilioRestException

from .models import PhoneOTP

logger = logging.getLogger(__name__)


class OTPRateLimited(Exception):
    """تم تجاوز الحد المسموح لطلبات الرمز."""


def _get_twilio_client():
    """إنشاء عميل Twilio (أو None إذا لم تُضبط الإعدادات)."""
    sid = getattr(settings, 'TWILIO_ACCOUNT_SID', '')
    token = getattr(settings, 'TWILIO_AUTH_TOKEN', '')
    if not sid or not token:
        return None
    return Client(sid, token)


def generate_otp(phone: str, purpose: str = PhoneOTP.Purpose.VERIFY) -> PhoneOTP:
    """
    توليد رمز جديد مع حدّين ضد التخمين وإغراق الرسائل:
    1) فاصل زمني بين كل رمزين (افتراضياً 60 ثانية).
    2) حد أقصى لعدد الرموز في الساعة (افتراضياً 5).
    بذلك أقصى عدد تخمينات ممكنة = 5 رموز × 5 محاولات = 25 في الساعة فقط.
    """
    now = timezone.now()
    cooldown = getattr(settings, 'OTP_RESEND_COOLDOWN_SECONDS', 60)
    max_per_hour = getattr(settings, 'OTP_MAX_SENDS_PER_HOUR', 5)

    recent = PhoneOTP.objects.filter(phone=phone, created_at__gte=now - timedelta(hours=1))
    last = recent.order_by('-created_at').first()
    if last and (now - last.created_at).total_seconds() < cooldown:
        raise OTPRateLimited('انتظر قليلاً قبل طلب رمز جديد.')
    if recent.count() >= max_per_hour:
        raise OTPRateLimited('تجاوزت الحد المسموح من الرموز، حاول بعد ساعة.')

    # إلغاء الرموز القديمة لنفس الغرض
    PhoneOTP.objects.filter(phone=phone, purpose=purpose, is_used=False).update(is_used=True)

    # secrets بدل random: مناسبة للأغراض الأمنية (غير قابلة للتوقع)
    code = f'{secrets.randbelow(1_000_000):06d}'
    expires_at = now + timedelta(minutes=getattr(settings, 'OTP_EXPIRY_MINUTES', 5))
    return PhoneOTP.objects.create(phone=phone, purpose=purpose, code=code, expires_at=expires_at)



def _send_sms(phone: str, body: str, code: str) -> bool:
    client = _get_twilio_client()
    if not client:
        if settings.DEBUG:
            # في التطوير فقط: نعرض الرمز في السجل لتسهيل الاختبار
            logger.warning(f'[SMS] Twilio not configured. Code for {phone}: {code}')
            return True
        # في الإنتاج لا نطبع الرمز أبداً، ونعتبر الإرسال فاشلاً
        logger.error('[SMS] Twilio is not configured; cannot send SMS')
        return False

    try:
        client.messages.create(body=body, from_=settings.TWILIO_PHONE_NUMBER, to=phone)
        return True
    except Exception:
        # أي خطأ (Twilio أو شبكة) لا يجب أن يُسقط الطلب بخطأ 500
        logger.exception(f'[SMS] failed to send to {phone}')
        return False





def send_otp_sms(phone: str, code: str) -> bool:

    minutes = getattr(settings, 'OTP_EXPIRY_MINUTES', 5)
    return _send_sms(
            phone, f'رمز التحقق الخاص بك هو: {code}\nصالح لمدة {minutes} دقائق.', code
                        )
    


def send_password_reset_sms(phone: str, code: str) -> bool:
    minutes = getattr(settings, 'OTP_EXPIRY_MINUTES', 5)
    return _send_sms(
        phone, f'رمز إعادة تعيين كلمة المرور: {code}\nصالح لمدة {minutes} دقائق.', code
    )





def verify_otp(phone: str, code: str , purpose: str = PhoneOTP.Purpose.VERIFY ) -> tuple[bool, str]:
    """
        التحقق من الرمز. يُرجع (نجاح, رسالة).
        select_for_update يقفل صف الرمز: بدونه يمكن إرسال مئات الطلبات المتوازية
        فتقرأ كلها attempts=0 وتتجاوز حد المحاولات.
        """
    max_attempts = getattr(settings, 'OTP_MAX_ATTEMPTS', 5)

    with transaction.atomic():
            otp = (
                PhoneOTP.objects.select_for_update()
                .filter(phone=phone, purpose=purpose, is_used=False)
                .order_by('-created_at')
                .first()
            )
            if not otp:
                return False, 'لا يوجد رمز تحقق صالح. اطلب رمزًا جديدًا.'
    
            if not otp.is_valid():
                return False, 'انتهت صلاحية الرمز. اطلب رمزًا جديدًا.'
    
            if otp.attempts >= max_attempts:
                otp.is_used = True
                otp.save(update_fields=['is_used'])
                return False, 'تجاوزت عدد المحاولات. اطلب رمزًا جديدًا.'
    
            # compare_digest: مقارنة بزمن ثابت (تمنع هجمات توقيت المقارنة)
            if not secrets.compare_digest(otp.code, code):
                otp.attempts += 1
                otp.save(update_fields=['attempts'])
                return False, f'الرمز غير صحيح. المحاولات المتبقية: {max_attempts - otp.attempts}'
    
            otp.is_used = True
            otp.save(update_fields=['is_used'])
            return True, 'تم التحقق بنجاح.'







def request_password_reset(phone: str) -> bool:
    """
    بدء إعادة تعيين كلمة المرور. إذا كان الرقم غير مسجّل نرجع True بصمت
    (حتى لا نكشف أي الأرقام مسجّلة). قد يرفع OTPRateLimited.
    """
    from accounts.models import User
    if not User.objects.filter(phone=phone).exists():
        return True

    otp = generate_otp(phone, PhoneOTP.Purpose.RESET)
    return send_password_reset_sms(phone, otp.code)