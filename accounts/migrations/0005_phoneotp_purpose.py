# 🆕 ملف جديد بالكامل: أنشئه بهذا المسار داخل مشروعك: accounts/migrations/0005_phoneotp_purpose.py

from django.db import migrations, models


def _normalize(raw):
    digits = ''.join(ch for ch in str(raw or '') if ch.isdigit() or ch == '+')
    if digits.startswith('00'):
        digits = '+' + digits[2:]
    elif digits.startswith('0'):
        digits = '+20' + digits[1:]
    elif not digits.startswith('+'):
        digits = '+' + digits
    return digits


def normalize_existing_phones(apps, schema_editor):
    """يحوّل الأرقام المخزّنة سابقاً (01012345678) إلى E.164 (+201012345678)."""
    User = apps.get_model('accounts', 'User')
    PhoneOTP = apps.get_model('accounts', 'PhoneOTP')

    for user in User.objects.all():
        new = _normalize(user.phone)
        if new != user.phone and not User.objects.filter(phone=new).exclude(pk=user.pk).exists():
            User.objects.filter(pk=user.pk).update(phone=new)

    for otp in PhoneOTP.objects.all():
        new = _normalize(otp.phone)
        if new != otp.phone:
            PhoneOTP.objects.filter(pk=otp.pk).update(phone=new)


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0004_phoneotp_user_is_phone_verified'),
    ]

    operations = [
        migrations.AddField(
            model_name='phoneotp',
            name='purpose',
            field=models.CharField(
                choices=[('verify', 'Verify'), ('reset', 'Reset')],
                default='verify',
                max_length=10,
            ),
        ),
        migrations.RunPython(normalize_existing_phones, migrations.RunPython.noop),
    ]
