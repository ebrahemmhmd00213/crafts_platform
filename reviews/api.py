from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import permissions, serializers, viewsets

from accounts.models import User
from orders.models import ServiceOrder
from .models import Review
from .permissions import IsAdmin, IsCustomer, IsReviewOwner
from .serializers import ReviewSerializer

EDIT_WINDOW = timedelta(hours=48)       # مهلة تعديل التقييم


class ReviewViewSet(viewsets.ModelViewSet):
    serializer_class = ReviewSerializer

    def get_permissions(self):
        if self.action == 'create':
            return [permissions.IsAuthenticated(), IsCustomer()]
        if self.action in ['update', 'partial_update']:
            return [permissions.IsAuthenticated(), IsCustomer(), IsReviewOwner()]
        if self.action == 'destroy':
            return [permissions.IsAuthenticated(), IsAdmin()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Review.objects.none()
        user = self.request.user
        base = Review.objects.select_related('order', 'customer', 'technician').order_by(
            '-created_at', '-id'
        )
        if user.role == User.Role.ADMIN or user.is_staff:
            return base.all()
        if user.role == User.Role.TECHNICIAN:
            return base.filter(technician=user)
        return base.filter(customer=user)

    def perform_create(self, serializer):
        order_id = serializer.validated_data['order'].pk
        try:
            with transaction.atomic():
                # نقفل الطلب ونعيد الفحص: الحالة قد تتغير بين التحقق والحفظ
                order = ServiceOrder.objects.select_for_update().get(pk=order_id)
                if order.status != ServiceOrder.Status.COMPLETED:
                    raise serializers.ValidationError(
                        'لا يمكن تقييم طلب غير مكتمل أو مُقيَّم مسبقاً'
                    )
                if not order.technician_id:
                    raise serializers.ValidationError('لا يوجد فني معيّن لهذا الطلب')
                # الـ signal بيشتغل جوه نفس الـ transaction: كله ينجح أو كله يتلغي
                serializer.save(customer=self.request.user, technician=order.technician)
        except IntegrityError:
            raise serializers.ValidationError('تم تقييم هذا الطلب مسبقاً')

    def perform_update(self, serializer):
        if timezone.now() - serializer.instance.created_at > EDIT_WINDOW:
            raise serializers.ValidationError('انتهت مهلة تعديل التقييم (48 ساعة)')
        # atomic: تعديل التقييم وإعادة حساب متوسط الفني (في الـ signal) يتمّوا معًا
        with transaction.atomic():
            serializer.save()