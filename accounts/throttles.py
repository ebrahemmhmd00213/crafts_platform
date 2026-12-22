# 🆕 ملف جديد بالكامل: أنشئه بهذا المسار داخل مشروعك: accounts/throttles.py

from rest_framework.throttling import AnonRateThrottle


class OTPRateThrottle(AnonRateThrottle):
    """حد لطلبات OTP/التحقق/إعادة التعيين حسب عنوان IP."""
    scope = 'otp'


class LoginRateThrottle(AnonRateThrottle):
    """حد لمحاولات تسجيل الدخول حسب عنوان IP."""
    scope = 'login'
