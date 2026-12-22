# 🆕 ملف جديد بالكامل: أنشئه بهذا المسار داخل مشروعك: accounts/phone.py

"""توحيد صيغة أرقام الهواتف إلى E.164 (مثال: +201012345678).

Twilio يقبل هذه الصيغة فقط، وتخزين الرقم بصيغة واحدة يمنع تكرار نفس
الرقم بصيغ مختلفة (01012345678 و +201012345678).
"""
import re

from django.conf import settings

E164_RE = re.compile(r'^\+[1-9]\d{9,14}$')

# تحويل الأرقام العربية (٠١٢...) إلى أرقام إنجليزية
_ARABIC_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')


def normalize_phone(raw) -> str:
    """يرجع الرقم بصيغة E.164 أو يرفع ValueError إذا كان غير صالح."""
    value = str(raw or '').translate(_ARABIC_DIGITS)
    value = re.sub(r'[\s\-().]', '', value)

    if value.startswith('00'):
        value = '+' + value[2:]
    elif value.startswith('0'):
        value = getattr(settings, 'DEFAULT_COUNTRY_CODE', '+20') + value[1:]
    elif not value.startswith('+'):
        value = '+' + value

    if not E164_RE.match(value):
        raise ValueError('invalid phone number')
    return value
