from rest_framework import serializers
from .models import User, TechnicianProfile

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from rest_framework import serializers

from .models import PhoneOTP, ServiceType, TechnicianProfile, User
from .phone import normalize_phone
from .services import OTPRateLimited, generate_otp, send_otp_sms


class PhoneNormalizerMixin:
    """أي serializer فيه حقل phone يوحّد صيغته قبل استخدامه."""

    def validate_phone(self, value):
        try:
            return normalize_phone(value)
        except ValueError:
            raise serializers.ValidationError('رقم الهاتف غير صالح')


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8)

    class Meta:
        model = User
        fields = ['username', 'password', 'phone', 'role']

    

    def validate_role(self, value):
        
        if  value not in  (User.Role.CUSTOMER,User.Role.TECHNICIAN):
            raise serializers.ValidationError('User type not allowed')
        return value
    
    

    

    def validate_phone(self, value):
            try:
                phone = normalize_phone(value)
            except ValueError:
                raise serializers.ValidationError('رقم الهاتف غير صالح')
            # الفحص هنا (بعد التوحيد) لأن UniqueValidator التلقائي يفحص القيمة الخام فقط
            if User.objects.filter(phone=phone).exists():
                raise serializers.ValidationError('رقم الهاتف مستخدم بالفعل')
            return phone

    def validate(self, attrs):
            # نمرّر المستخدم ليعمل UserAttributeSimilarityValidator
            user = User(username=attrs.get('username'), phone=attrs.get('phone'))
            try:
                validate_password(attrs['password'], user)
            except DjangoValidationError as e:
                raise serializers.ValidationError({'password': list(e.messages)})
            return attrs
    
    def create(self, validated_data):
            password = validated_data.pop('password')
            try:
                # atomic: لو فشل إرسال الرمز يُلغى إنشاء المستخدم بالكامل
                with transaction.atomic():
                    user = User(**validated_data)
                    user.set_password(password)
                    user.is_phone_verified = False
                    user.save()
    
                    otp = generate_otp(user.phone, PhoneOTP.Purpose.VERIFY)
                    if not send_otp_sms(user.phone, otp.code):
                        raise serializers.ValidationError(
                            {'phone': 'تعذر إرسال رمز التحقق، حاول لاحقاً'}
                        )
            except OTPRateLimited as e:
                raise serializers.ValidationError({'phone': str(e)})
            except IntegrityError:
                # سباق نادر: مستخدمان سجّلا نفس الرقم في نفس اللحظة
                raise serializers.ValidationError({'phone': 'رقم الهاتف مستخدم بالفعل'})
            return user



class TechnicianProfileSerializer(serializers.ModelSerializer):
   
    service_type = serializers.PrimaryKeyRelatedField(
            queryset=ServiceType.objects.filter(is_active=True)
        )
    class Meta:
        model = TechnicianProfile
        fields = ['service_type', 'id_document', 'photo', 'status']
        read_only_fields = ['status']  


class UserProfileSerializer(serializers.ModelSerializer):
    """بروفايل المستخدم — للقراءة والتعديل."""
    class Meta:
        model = User
        fields = [
            'id', 'username', 'email', 'role', 'phone',
            'latitude', 'longitude', 'fcm_token',
            'is_phone_verified', 'date_joined', 'last_login',
        ]
        read_only_fields = [
            'id', 'username', 'role', 'phone','fcm_token',
            'is_phone_verified', 'date_joined', 'last_login',
        ]

        extra_kwargs = {
                    'latitude': {'min_value': -90, 'max_value': 90},
                    'longitude': {'min_value': -180, 'max_value': 180},
                }


class VerifyOTPSerializer(PhoneNormalizerMixin, serializers.Serializer):
    phone = serializers.CharField(max_length=20)
    code = serializers.RegexField(r'^[0-9]{6}$', max_length=6, min_length=6)


class ResendOTPSerializer(PhoneNormalizerMixin,serializers.Serializer):
    phone = serializers.CharField(max_length=20)




class PasswordResetRequestSerializer(PhoneNormalizerMixin,serializers.Serializer):
    phone = serializers.CharField(max_length=20)


class PasswordResetConfirmSerializer(PhoneNormalizerMixin,serializers.Serializer):
    phone = serializers.CharField(max_length=20)
    code = serializers.RegexField(r'^[0-9]{6}$', max_length=6, min_length=6)
    new_password = serializers.CharField(min_length=8, write_only=True)



