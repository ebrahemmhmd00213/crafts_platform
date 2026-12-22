from django.db import IntegrityError, transaction
from decimal import Decimal, InvalidOperation
from orders.notifications import notify_new_offer
from django.utils import timezone

from rest_framework import permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from accounts.models import TechnicianProfile, User
from orders.models import ServiceOrder
from .models import Offer
from .permissions import (
    IsApprovedTechnician, IsCustomer, IsOfferOrderOwner, IsOfferOwner, IsTechnician,
)
from .serializers import OfferSerializer

MAX_OFFERS_PER_ORDER = 5


def update_response_time(technician, order, offer):
    """
    تحديث متوسط زمن استجابة الفني (بالدقائق) = الوقت من إنشاء الطلب حتى أول عرض.
    كان الحقل avg_response_minutes ثابتاً على 60 ولا يحدّثه أي كود،
    فكان معيار "سرعة الاستجابة" في ترتيب الفنيين معطّلاً فعلياً.
    """
    profile = getattr(technician, 'tech_profile', None)
    if profile is None:
        return

    minutes = (offer.created_at - order.created_at).total_seconds() / 60
    minutes = max(0.0, min(minutes, 24 * 60))   # سقف 24 ساعة حتى لا يشوّه عرضٌ متأخر المتوسط

    previous = Offer.objects.filter(technician=technician).exclude(pk=offer.pk).count()
    if previous == 0:
        new_avg = minutes   # أول عرض: نستبدل القيمة الافتراضية (60)
    else:
        # متوسط تراكمي: (المتوسط القديم × عدد القديم + الجديد) ÷ (عدد القديم + 1)
        new_avg = (profile.avg_response_minutes * previous + minutes) / (previous + 1)

    TechnicianProfile.objects.filter(pk=profile.pk).update(avg_response_minutes=round(new_avg, 1))


class OfferViewSet(viewsets.ModelViewSet):
    serializer_class = OfferSerializer

    def get_permissions(self):
            if self.action == 'create':
                return [permissions.IsAuthenticated(), IsApprovedTechnician()]
            if self.action == 'accept':
                return [permissions.IsAuthenticated(), IsCustomer(), IsOfferOrderOwner()]
            if self.action in ['update', 'partial_update', 'destroy']:
                return [permissions.IsAuthenticated(), IsTechnician(), IsOfferOwner()]
            return [permissions.IsAuthenticated()]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Offer.objects.none()
        user = self.request.user
        base = Offer.objects.filter(order__is_deleted=False).select_related(
            'order', 'technician__tech_profile'
        )
        if user.role == User.Role.TECHNICIAN:
            return base.filter(technician=user)
        if user.role == User.Role.ADMIN or user.is_staff:
            return base.all()
        return base.filter(order__customer=user)

    def perform_create(self, serializer):
        user = self.request.user
        with transaction.atomic():
            # قفل الطلب: يمنع تجاوز حد الـ 5 عروض لو أرسل فنيّان في نفس اللحظة
            order = ServiceOrder.objects.select_for_update().get(
                id=serializer.validated_data['order'].id
            )
            # نعيد الفحص بعد القفل: الحالة قد تتغير بين التحقق والقفل
            if order.is_deleted or order.status not in [
                ServiceOrder.Status.OPEN, ServiceOrder.Status.OFFERS_RECEIVED
            ]:
                raise serializers.ValidationError('الطلب لا يستقبل عروضاً حالياً')
            if order.offers.count() >= MAX_OFFERS_PER_ORDER:
                raise serializers.ValidationError('تم الوصول للحد الأقصى (5 عروض)')

            try:
                # savepoint داخلي: IntegrityError في PostgreSQL يُفسد المعاملة كلها
                with transaction.atomic():
                    offer = serializer.save(technician=user)
            except IntegrityError:
                raise serializers.ValidationError('قدمت عرضاً مسبقاً')

            if order.status == ServiceOrder.Status.OPEN:
                order.status = ServiceOrder.Status.OFFERS_RECEIVED
                order.save(update_fields=['status', 'updated_at'])

            update_response_time(user, order, offer)

            # ← الإضافة الجديدة: إشعار العميل بعد نجاح الحفظ فعلاً
            transaction.on_commit(lambda: notify_new_offer(order, offer), robust=True)

    
    
    def perform_update(self, serializer):
        with transaction.atomic():
            # نقفل الطلب أولاً ثم العرض، نفس الترتيب في كل الدوال لتجنب deadlock
            order = ServiceOrder.objects.select_for_update().get(pk=serializer.instance.order_id)
            offer = Offer.objects.select_for_update().get(pk=serializer.instance.pk)
            if (offer.is_accepted or offer.is_locked or order.is_deleted
                    or order.status not in [ServiceOrder.Status.OPEN,
                                            ServiceOrder.Status.OFFERS_RECEIVED]):
                raise serializers.ValidationError('لا يمكن تعديل هذا العرض')
            serializer.save()

    def perform_destroy(self, instance):
        with transaction.atomic():
            order = ServiceOrder.objects.select_for_update().get(pk=instance.order_id)
            offer = Offer.objects.select_for_update().filter(pk=instance.pk).first()
            if offer is None:
                return
            if offer.is_accepted or offer.is_locked:
                raise serializers.ValidationError('لا يمكن حذف عرض مقبول أو مقفل')
            offer.delete()
            # آخر عرض اتحذف: الطلب يرجع "مفتوح" (كان بيفضل offers_received بدون عروض)
            if order.status == ServiceOrder.Status.OFFERS_RECEIVED and not order.offers.exists():
                order.status = ServiceOrder.Status.OPEN
                order.save(update_fields=['status', 'updated_at'])

            
    
    
    @action(detail=True, methods=['post'])
    def accept(self, request, pk=None):
        from chat.models import Conversation

        offer_ref = self.get_object()   # يتحقق من الصلاحيات
        try:
            expected_price = Decimal(str(request.data.get('price')))
        except (InvalidOperation, TypeError):
            return Response({'error': 'price مطلوب (السعر الذي رآه العميل)'}, status=400)

        with transaction.atomic():
            order = ServiceOrder.objects.select_for_update().get(pk=offer_ref.order_id)
            offer = Offer.objects.select_for_update().filter(pk=offer_ref.pk).first()

            if offer is None:
                return Response({'error': 'العرض لم يعد موجوداً'}, status=404)
            if order.is_deleted:
                return Response({'error': 'الطلب غير متاح'}, status=400)
            if offer.is_accepted:
                return Response({'error': 'هذا العرض مقبول بالفعل'}, status=400)
            if order.status != ServiceOrder.Status.OFFERS_RECEIVED:
                return Response({'error': f'لا يمكن القبول من الحالة {order.status}'}, status=400)
            if offer.price != expected_price:
                return Response(
                    {'error': 'تغيّر سعر العرض، راجعه ثم أعد المحاولة',
                     'current_price': str(offer.price)},
                    status=409,
                )

            tech = offer.technician
            profile = getattr(tech, 'tech_profile', None) if tech else None
            if (tech is None or not tech.is_active or profile is None
                    or profile.status != TechnicianProfile.Status.APPROVED):
                return Response({'error': 'الفني صاحب العرض لم يعد متاحاً'}, status=400)

            order.offers.exclude(id=offer.id).update(
                                             is_accepted=False, is_locked=True, updated_at=timezone.now()
                                                        )

            offer.is_accepted = True
            offer.is_locked = True
            offer.save(update_fields=['is_accepted', 'is_locked', 'updated_at'])

            order.technician = tech
            order.status = ServiceOrder.Status.ASSIGNED
            order.final_price = offer.price
            order.save(update_fields=['technician', 'status', 'final_price', 'updated_at'])

            Conversation.objects.get_or_create(
                order=order,
                defaults={'customer': order.customer, 'technician': tech},
            )

        from orders.notifications import notify_offer_accepted
        notify_offer_accepted(order)
        return Response({
            'status': 'accepted',
            'order_id': order.id,
            'order_status': order.status,
            'technician_id': order.technician_id,
            'final_price': str(order.final_price),
        })