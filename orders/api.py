# orders/api.py
import logging

 
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from PIL import Image, UnidentifiedImageError
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from accounts.models import TechnicianProfile, User
from .models import OrderImage, ServiceOrder
from .permissions import IsAssignedTechnician, IsCustomer, IsOrderOwner, IsTechnician
from .serializers import ServiceOrderSerializer
from .services import find_nearby_technicians
from .tasks import notify_nearby_technicians

logger = logging.getLogger(__name__)

MAX_IMAGES_PER_ORDER = 5
MAX_IMAGE_SIZE = 5 * 1024 * 1024          # 5MB
ALLOWED_IMAGE_FORMATS = {'JPEG', 'PNG', 'WEBP'}

class OrderCreateThrottle(UserRateThrottle):
    scope = 'order_create'
    rate = '10/hour'

def validate_image_file(f):
    """
    تحقق حقيقي من الصورة: نفتح الملف بمكتبة Pillow ونتأكد من محتواه.
    (فحص content_type وحده لا يكفي لأن العميل هو من يكتبه ويمكنه تزويره.)
    """
    if f.size > MAX_IMAGE_SIZE:
        raise ValidationError(f'الصورة {f.name} تتجاوز 5MB')
    try:
        img = Image.open(f)
        img.verify()
        fmt = img.format
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError,
            Image.DecompressionBombError):
        raise ValidationError(f'الملف {f.name} ليس صورة صالحة')
    
    if fmt not in ALLOWED_IMAGE_FORMATS:
        raise ValidationError(f'صيغة الصورة {f.name} غير مدعومة (JPEG/PNG/WEBP فقط)')
    f.seek(0)


def _dispatch_notifications(order_id, tech_ids):
    """
    إرسال مهمة الإشعارات إلى Celery. لو Redis متوقف لا نُفشل الطلب:
    الطلب نفسه اتحفظ بالفعل، وفقدان إشعار أهون من إرجاع 500 للعميل
    (فيعيد الإرسال ويتكرر الطلب).
    """
    try:
        notify_nearby_technicians.delay(order_id, tech_ids)
    except Exception:
        logger.exception(f'Could not queue notifications for order {order_id}')


class ServiceOrderViewSet(viewsets.ModelViewSet):
    serializer_class = ServiceOrderSerializer

    # ─────────────────────────────────────────────
    # الصلاحيات حسب الإجراء
    # ─────────────────────────────────────────────
    def get_permissions(self):
            if self.action == 'create':
                return [permissions.IsAuthenticated(), IsCustomer()]
            # cancel كان يفتقد هنا: permission_classes داخل @action تُتجاهل
            # لأننا عملنا override لـ get_permissions.
            if self.action in ['update', 'partial_update', 'destroy', 'cancel']:
                return [permissions.IsAuthenticated(), IsCustomer(), IsOrderOwner()]
            if self.action in ['start', 'complete', 'withdraw']:
                return [permissions.IsAuthenticated(), IsTechnician(), IsAssignedTechnician()]
            return [permissions.IsAuthenticated()]
    def get_throttles(self):
        if self.action == 'create':
            return [OrderCreateThrottle()]
        return []

    # ─────────────────────────────────────────────
    # تصفية البيانات حسب الدور والإجراء
    # ─────────────────────────────────────────────
    def get_queryset(self):

            if getattr(self, 'swagger_fake_view', False):
                return ServiceOrder.objects.none()
            
            user = self.request.user
            base = ServiceOrder.objects.filter(is_deleted=False).select_related(
                'customer', 'technician', 'service_type'
            ).order_by('-created_at')
    
            if user.role == User.Role.CUSTOMER:
                return base.filter(customer=user)
    
            if user.role == User.Role.TECHNICIAN:
                # الفني غير المعتمد لا يرى أي طلب (وإلا رأى مواقع العملاء قبل مراجعة هويته)
                profile = getattr(user, 'tech_profile', None)
                if profile is None or profile.status != TechnicianProfile.Status.APPROVED:
                    return base.none()
    
                if self.action in ['start', 'complete', 'withdraw']:
                    return base.filter(technician=user)
    
                if self.action == 'retrieve':
                    return base.filter(
                        Q(status__in=['open', 'offers_received'],
                          service_type_id=profile.service_type_id)
                        | Q(technician=user)
                    )
    
                return base.filter(
                    Q(status__in=['open', 'offers_received'],
                      service_type_id=profile.service_type_id)
                    | Q(technician=user, status__in=['assigned', 'in_progress'])
                )
    
            if user.role == User.Role.ADMIN or user.is_staff:
                return base.all()
            return base.none()

    # ─────────────────────────────────────────────
    # إنشاء الطلب (مع الصور والإشعارات)
    # ─────────────────────────────────────────────
    def perform_create(self, serializer):
            images = self.request.FILES.getlist('images')
            if len(images) > MAX_IMAGES_PER_ORDER:
                raise ValidationError(f'الحد الأقصى {MAX_IMAGES_PER_ORDER} صور لكل طلب')
            # نتحقق من الصور قبل إنشاء أي شيء في القاعدة
            for img in images:
                validate_image_file(img)
    
            with transaction.atomic():
                order = serializer.save(customer=self.request.user)
                for img in images:
                    OrderImage.objects.create(order=order, image=img)
    
                tech_ids = [t.user_id for t in find_nearby_technicians(order)]
                if tech_ids:
                    # on_commit: لا نرسل الإشعار إلا بعد نجاح حفظ الطلب فعلاً
                    transaction.on_commit(lambda: _dispatch_notifications(order.id, tech_ids))
    
            logger.info(
                f'Order {order.id} created by user {self.request.user.id}, '
                f'notifying {len(tech_ids)} technicians'
            )

    # ─────────────────────────────────────────────
    # حذف منطقي فقط
    # ─────────────────────────────────────────────
    def destroy(self, request, *args, **kwargs):
        order_id = self.get_object().pk
        with transaction.atomic():
            order = ServiceOrder.objects.select_for_update().get(pk=order_id)

            if order.status in [ServiceOrder.Status.COMPLETED, ServiceOrder.Status.REVIEWED]:
                return Response({'error': 'لا يمكن حذف طلب مكتمل أو مُقيَّم'}, status=400)
            if order.status in [ServiceOrder.Status.ASSIGNED, ServiceOrder.Status.IN_PROGRESS]:
                return Response(
                    {'error': 'الطلب مُعيَّن لفني. استخدم الإلغاء بدل الحذف حتى يصله إشعار'},
                    status=400,
                )

            order.is_deleted = True
            order.deleted_at = timezone.now()
            order.save(update_fields=['is_deleted', 'deleted_at', 'updated_at'])

        logger.info(f'Order {order.id} soft-deleted by user {request.user.id}')
        return Response(status=204)


        # ─────────────────────────────────────────────
    # التعديل مسموح فقط وهو مفتوح أو عليه عروض (الفحص تحت القفل)
    # ─────────────────────────────────────────────
    def perform_update(self, serializer):
        with transaction.atomic():
            order = ServiceOrder.objects.select_for_update().get(pk=serializer.instance.pk)
            if order.is_deleted or order.status not in [
                ServiceOrder.Status.OPEN,
                ServiceOrder.Status.OFFERS_RECEIVED,
            ]:
                raise ValidationError('لا يمكن تعديل الطلب بعد تعيين فني أو إنهائه أو إلغائه')
            # نحفظ على الصف المقفول الحديث، مش النسخة المحمّلة قبل القفل
            serializer.instance = order
            serializer.save()
    
    # ─────────────────────────────────────────────
    # الفني يبدأ التنفيذ
    # ─────────────────────────────────────────────
    @action(detail=True, methods=['post'])
    def start(self, request, pk=None):
        order_id = self.get_object().pk
        with transaction.atomic():
            order = ServiceOrder.objects.select_for_update().get(pk=order_id)
            if order.status != ServiceOrder.Status.ASSIGNED or order.technician_id != request.user.id:
                return Response({'error': f'لا يمكن البدء من الحالة {order.status}'}, status=400)
            order.status = ServiceOrder.Status.IN_PROGRESS
            order.started_at = timezone.now()
            order.save(update_fields=['status', 'started_at', 'updated_at'])

        from orders.notifications import notify_order_started
        notify_order_started(order)
        logger.info(f'Order {order.id} started by technician {request.user.id}')
        return Response(ServiceOrderSerializer(order).data)

    
    # ─────────────────────────────────────────────
    # ✅ إصلاح الخطأ 6: السعر = سعر العرض المقبول (لا يُدخله الفني)
    # ─────────────────────────────────────────────
    @action(detail=True, methods=['post'])
    def complete(self, request, pk=None):
        order_id = self.get_object().pk   # get_object يتحقق من الصلاحيات
    
        from commissions.services import create_commission
        try:
            # atomic: تغيير الحالة + إنشاء العمولة يحدثان معاً أو لا يحدث أيٌّ منهما
            with transaction.atomic():
                    # قفل الصف: يمنع ضغطتين متزامنتين على "إنهاء" من تنفيذه مرتين
                order = ServiceOrder.objects.select_for_update().get(pk=order_id)
    
                if order.status != ServiceOrder.Status.IN_PROGRESS:
                    return Response(
                            {'error': f'لا يمكن إكمال طلب في الحالة {order.status}'}, status=400
                        )
    
                accepted_offer = order.offers.filter(is_accepted=True).first()
                if not accepted_offer:
                    return Response({'error': 'لا يوجد عرض مقبول لهذا الطلب'}, status=400)
    
                order.final_price = accepted_offer.price
                order.status = ServiceOrder.Status.COMPLETED
                order.completed_at = timezone.now()
                order.save(update_fields=['final_price', 'status', 'completed_at', 'updated_at'])
    
                    # لو فشلت العمولة (ValueError) يُلغى الإنهاء كله بدل إخفاء الخطأ
                create_commission(order)
        except ValueError as e:
            logger.error(f'Commission failed for order {order_id}: {e}')
            return Response({'error': str(e)}, status=400)
    
        from orders.notifications import notify_order_completed
        notify_order_completed(order)
    
        logger.info(f'Order {order.id} completed by technician {request.user.id}')
        return Response(ServiceOrderSerializer(order).data)

    # ─────────────────────────────────────────────
    # العميل يلغي الطلب
    # ─────────────────────────────────────────────
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        order_id = self.get_object().pk
        with transaction.atomic():
            order = ServiceOrder.objects.select_for_update().get(pk=order_id)
            if order.status not in [
                ServiceOrder.Status.OPEN,
                ServiceOrder.Status.OFFERS_RECEIVED,
                ServiceOrder.Status.ASSIGNED,
            ]:
                return Response({'error': f'لا يمكن الإلغاء من الحالة {order.status}'}, status=400)

            technician = order.technician      # نحتفظ به للإشعار قبل التفريغ
            order.status = ServiceOrder.Status.CANCELLED
            order.technician = None
            order.final_price = None
            order.save(update_fields=['status', 'technician', 'final_price', 'updated_at'])
            order.offers.update(is_locked=True, updated_at=timezone.now())

        if technician:
            from orders.notifications import notify_order_cancelled
            notify_order_cancelled(order, technician=technician)
        logger.info(f'Order {order.id} cancelled by customer {request.user.id}')
        return Response(ServiceOrderSerializer(order).data)

    # ─────────────────────────────────────────────
    # ✅ إضافة: الفني ينسحب من الطلب
    # ─────────────────────────────────────────────
    @action(detail=True, methods=['post'])
    def withdraw(self, request, pk=None):
        order_id = self.get_object().pk

        from chat.models import Conversation
        with transaction.atomic():
            order = ServiceOrder.objects.select_for_update().get(pk=order_id)

            if order.status != ServiceOrder.Status.ASSIGNED:
                return Response({'error': 'لا يمكن الانسحاب إلا من طلب مُعيَّن'}, status=400)

            # نحذف عرض الفني المنسحب: لو بقي لأمكن للعميل قبوله مرة أخرى
            order.offers.filter(is_accepted=True, technician=request.user).delete()
            # باقي العروض كانت مقفولة عند القبول، نفتحها ليختار العميل منها
            order.offers.update(is_locked=False, updated_at=timezone.now())
            # محادثة الفني المنسحب تُحذف: الفني الجديد يجب ألا يرى رسائلها
            Conversation.objects.filter(order=order).delete()

            order.technician = None
            order.final_price = None
            # إن لم يتبقَّ أي عرض يعود الطلب "مفتوحاً"
            order.status = (
                ServiceOrder.Status.OFFERS_RECEIVED
                if order.offers.exists()
                else ServiceOrder.Status.OPEN
            )
            order.save(update_fields=['technician', 'status', 'final_price', 'updated_at'])

        from orders.notifications import notify_technician_withdrew
        notify_technician_withdrew(order)

        logger.info(f'Technician {request.user.id} withdrew from order {order.id}')
        return Response(ServiceOrderSerializer(order, context={'request': request}).data)




