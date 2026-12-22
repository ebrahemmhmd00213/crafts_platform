from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from rest_framework import generics, permissions, serializers, status
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.views import TokenObtainPairView

from .models import PhoneOTP, TechnicianProfile, User
from .serializers import (
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    RegisterSerializer,
    ResendOTPSerializer,
    TechnicianProfileSerializer,
    UserProfileSerializer,
    VerifyOTPSerializer,
)
from .services import (
    OTPRateLimited,
    generate_otp,
    request_password_reset,
    send_otp_sms,
    verify_otp,
)
from .throttles import LoginRateThrottle, OTPRateThrottle

class ThrottledTokenObtainPairView(TokenObtainPairView):
    """تسجيل الدخول مع حد لعدد المحاولات (ضد تخمين كلمات المرور)."""
    throttle_classes = [LoginRateThrottle]
# ╚══ [تعديل 1] نهاية



class RegisterView(generics.CreateAPIView):
    queryset = User.objects.all()
    serializer_class = RegisterSerializer
    permission_classes = [permissions.AllowAny]
    throttle_classes = [OTPRateThrottle]


class TechnicianProfileView(generics.CreateAPIView):
    serializer_class = TechnicianProfileSerializer

    def perform_create(self, serializer):
            user = self.request.user
            if user.role != User.Role.TECHNICIAN:
                raise PermissionDenied('هذا الإجراء للفنيين فقط')
            if TechnicianProfile.objects.filter(user=user).exists():
                raise ValidationError('لديك ملف فني بالفعل')
            try:
                serializer.save(user=user)
            except IntegrityError:
                raise ValidationError('لديك ملف فني بالفعل')

class VerifyOTPView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [OTPRateThrottle]


    @extend_schema(request=VerifyOTPSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request):
            s = VerifyOTPSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            phone = s.validated_data['phone']
    
            ok, message = verify_otp(phone, s.validated_data['code'], PhoneOTP.Purpose.VERIFY)
            if not ok:
                return Response({'error': message}, status=status.HTTP_400_BAD_REQUEST)
    
            updated = User.objects.filter(phone=phone).update(is_phone_verified=True)
            if not updated:
                return Response({'error': 'المستخدم غير موجود'}, status=status.HTTP_404_NOT_FOUND)
            return Response({'status': 'verified', 'message': message})


class ResendOTPView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [OTPRateThrottle]

    @extend_schema(request=ResendOTPSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request):
            s = ResendOTPSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            phone = s.validated_data['phone']
    
            # الرد دائماً 'sent' حتى لا نكشف هل الرقم مسجّل أم لا،
            # ولا نرسل SMS لحساب مفعّل أصلاً (توفيراً للتكلفة).
            if User.objects.filter(phone=phone, is_phone_verified=False).exists():
                try:
                    otp = generate_otp(phone, PhoneOTP.Purpose.VERIFY)
                except OTPRateLimited as e:
                    return Response({'error': str(e)}, status=status.HTTP_429_TOO_MANY_REQUESTS)
                if not send_otp_sms(phone, otp.code):
                    return Response(
                        {'error': 'فشل إرسال الرمز'}, status=status.HTTP_503_SERVICE_UNAVAILABLE
                    )
            return Response({'status': 'sent'})


    







class ProfileView(generics.RetrieveUpdateAPIView):
    """عرض/تعديل بروفايل المستخدم الحالي."""
    serializer_class = UserProfileSerializer

    def get_object(self):
        return self.request.user


class PasswordResetRequestView(APIView):
    """بدء إعادة تعيين كلمة المرور (يرسل OTP)."""
    permission_classes = [permissions.AllowAny]
    throttle_classes = [OTPRateThrottle]

    @extend_schema(request=PasswordResetRequestSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request):
            s = PasswordResetRequestSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            try:
                request_password_reset(s.validated_data['phone'])
            except OTPRateLimited as e:
                return Response({'error': str(e)}, status=status.HTTP_429_TOO_MANY_REQUESTS)
            return Response({'status': 'sent'})


class PasswordResetConfirmView(APIView):
    """تأكيد إعادة التعيين (OTP + كلمة مرور جديدة)."""
    permission_classes = [permissions.AllowAny]
    throttle_classes = [OTPRateThrottle]

    @extend_schema(request=PasswordResetConfirmSerializer, responses=OpenApiTypes.OBJECT)
    def post(self, request):
            s = PasswordResetConfirmSerializer(data=request.data)
            s.is_valid(raise_exception=True)
            phone = s.validated_data['phone']
            new_password = s.validated_data['new_password']
    
            user = User.objects.filter(phone=phone).first()
    
            # نفحص قوة كلمة المرور قبل استهلاك الرمز، حتى لا يضيع الرمز بسبب كلمة ضعيفة
            if user:
                try:
                    validate_password(new_password, user)
                except DjangoValidationError as e:
                    return Response(
                        {'error': list(e.messages)}, status=status.HTTP_400_BAD_REQUEST
                    )
    
            ok, message = verify_otp(phone, s.validated_data['code'], PhoneOTP.Purpose.RESET)
            if not ok or not user:
                return Response(
                    {'error': message if not ok else 'الرمز غير صحيح'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
    
            user.set_password(new_password)
            user.save(update_fields=['password'])
    
            # إبطال كل جلسات الدخول القديمة (قد يكون المهاجم ما زال مسجّلاً)
            for token in OutstandingToken.objects.filter(user=user):
                BlacklistedToken.objects.get_or_create(token=token)
    
            return Response({'status': 'reset', 'message': 'تم تغيير كلمة المرور بنجاح'})

class RegisterFCMTokenView(APIView):
    """تسجيل/تحديث FCM token للمستخدم."""

    @extend_schema(
        request=inline_serializer(
            name='FCMTokenRequest',
            fields={'fcm_token': serializers.CharField(max_length=255)},
        ),
        responses=OpenApiTypes.OBJECT,
                                )
    def post(self, request):
        token = request.data.get('fcm_token')
        if not isinstance(token, str) or not token.strip():
            return Response({'error': 'fcm_token مطلوب'}, status=400)
        token = token.strip()
        if len(token) > 255:
            return Response({'error': 'fcm_token طويل جداً'}, status=400)

        # نفس الجهاز قد يسجّل دخول بحساب آخر: نفرّغ التوكن من أي حساب سابق
        # حتى لا تصل إشعارات مستخدم إلى مستخدم آخر.
        User.objects.filter(fcm_token=token).exclude(pk=request.user.pk).update(fcm_token='')

        request.user.fcm_token = token
        request.user.save(update_fields=['fcm_token'])
        return Response({'status': 'registered'})


