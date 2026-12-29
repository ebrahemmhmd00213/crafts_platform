"""
واجهة الدعم الفني: /api/support/...

  - كل ViewSet للقراءة فقط (متابعة)، وفيه إجراءات تصحيح محدودة ومسجّلة
  - الصلاحية لكل إجراء من permission_map (الافتراضي المنع)
  - مفيش تعديل حر لأي حقل: كل تصحيح عبارة عن إجراء محدد بسبب إجباري

ما بنعدّلش ViewSets الطلبات والعروض والشات الأصلية: دي ليها عملاؤها وفنييها،
وأي دور تاني بيشوف فيها "لا شيء".
"""
from django.db.models import Count
from drf_spectacular.utils import extend_schema
from rest_framework import filters, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from chat.models import Conversation
from chat.pagination import MessageCursorPagination
from commissions.models import Commission
from offers.models import Offer
from orders.models import ServiceOrder
from reviews.models import Review

from . import services
from .models import SupportAuditLog
from .permissions import SupportPermission
from .serializers import (
    ReasonSerializer,
    SupportAuditLogSerializer,
    SupportCommissionSerializer,
    SupportConversationSerializer,
    SupportMessageSerializer,
    SupportOfferSerializer,
    SupportOrderSerializer,
    SupportReviewSerializer,
)
from .services import SupportActionError


def int_param(request, name):
    value = request.query_params.get(name)
    return int(value) if value and value.isdigit() else None


class SupportViewSet(viewsets.ReadOnlyModelViewSet):
    permission_classes = [permissions.IsAuthenticated, SupportPermission]
    permission_map = {}

    def run_action(self, request, service, removed=False):
        """يتحقق من السبب، وينفّذ الإجراء، ويحوّل الأخطاء لـ 400."""
        obj = self.get_object()
        reason = ReasonSerializer(data=request.data)
        reason.is_valid(raise_exception=True)
        try:
            service(obj, request.user, reason.validated_data['reason'])
        except SupportActionError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if removed:
            return Response({'status': 'removed'})
        fresh = self.get_queryset().get(pk=obj.pk)
        return Response(self.get_serializer(fresh).data)


# ═════════════════════════════════════════════
# الطلبات
# ═════════════════════════════════════════════
class SupportOrderViewSet(SupportViewSet):
    """متابعة الطلبات (بما فيها المحذوفة) + إلغاء طلب عالق."""
    serializer_class = SupportOrderSerializer
    filter_backends = [filters.SearchFilter]
    search_fields = [
        'title', 'customer__username', 'customer__phone',
        'technician__username', 'technician__phone',
    ]
    permission_map = {
        'list': 'view_orders',
        'retrieve': 'view_orders',
        'force_cancel': 'manage_orders',
    }

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return ServiceOrder.objects.none()
        queryset = (
            ServiceOrder.objects
            .select_related('customer', 'technician', 'service_type', 'commission')
            .annotate(offers_count=Count('offers'))
            .order_by('-created_at', '-id')
        )
        params = self.request.query_params
        if params.get('status'):
            queryset = queryset.filter(status=params['status'])
        if params.get('is_deleted') in ('true', 'false'):
            queryset = queryset.filter(is_deleted=params['is_deleted'] == 'true')
        for param, field in (('customer', 'customer_id'), ('technician', 'technician_id')):
            value = int_param(self.request, param)
            if value is not None:
                queryset = queryset.filter(**{field: value})
        return queryset

    @extend_schema(request=ReasonSerializer, responses=SupportOrderSerializer)
    @action(detail=True, methods=['post'], url_path='force-cancel')
    def force_cancel(self, request, pk=None):
        return self.run_action(request, services.force_cancel_order)


# ═════════════════════════════════════════════
# العروض
# ═════════════════════════════════════════════
class SupportOfferViewSet(SupportViewSet):
    """متابعة العروض + حذف عرض مخالف."""
    serializer_class = SupportOfferSerializer
    permission_map = {
        'list': 'view_offers',
        'retrieve': 'view_offers',
        'remove': 'manage_offers',
    }

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Offer.objects.none()
        queryset = Offer.objects.select_related('order', 'technician').order_by('-created_at', '-id')
        order_id = int_param(self.request, 'order')
        if order_id is not None:
            queryset = queryset.filter(order_id=order_id)
        technician_id = int_param(self.request, 'technician')
        if technician_id is not None:
            queryset = queryset.filter(technician_id=technician_id)
        return queryset

    @extend_schema(request=ReasonSerializer, responses=None)
    @action(detail=True, methods=['post'])
    def remove(self, request, pk=None):
        return self.run_action(request, services.remove_offer, removed=True)


# ═════════════════════════════════════════════
# المحادثات (قراءة فقط، وكل قراءة بتتسجّل)
# ═════════════════════════════════════════════
class SupportConversationViewSet(SupportViewSet):
    """متابعة المحادثات. قراءة الرسائل بتتسجّل في سجل المراجعة ولا تعلّم أي رسالة كمقروءة."""
    serializer_class = SupportConversationSerializer
    permission_map = {
        'list': 'view_chat',
        'retrieve': 'view_chat',
        'messages': 'view_chat',
    }

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Conversation.objects.none()
        queryset = (
            Conversation.objects
            .select_related('order', 'customer', 'technician')
            .annotate(messages_count=Count('messages'))
            .order_by('-updated_at', '-id')
        )
        order_id = int_param(self.request, 'order')
        if order_id is not None:
            queryset = queryset.filter(order_id=order_id)
        return queryset

    @extend_schema(responses=SupportMessageSerializer(many=True))
    @action(detail=True, methods=['get'])
    def messages(self, request, pk=None):
        conversation = self.get_object()
        # نسجّل فتح المحادثة مرة واحدة: صفحات التمرير اللي بعدها (cursor) من نفس الجلسة
        if 'cursor' not in request.query_params:
            services.write_audit(
                request.user, 'chat.view_messages', 'conversation', conversation.pk,
            )
        paginator = MessageCursorPagination()
        page = paginator.paginate_queryset(
            conversation.messages.select_related('sender'), request, view=self,
        )
        data = SupportMessageSerializer(page, many=True).data
        return paginator.get_paginated_response(data)


# ═════════════════════════════════════════════
# التقييمات
# ═════════════════════════════════════════════
class SupportReviewViewSet(SupportViewSet):
    """متابعة التقييمات + حذف تقييم مخالف."""
    serializer_class = SupportReviewSerializer
    permission_map = {
        'list': 'view_reviews',
        'retrieve': 'view_reviews',
        'remove': 'moderate_reviews',
    }

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Review.objects.none()
        queryset = Review.objects.select_related(
            'order', 'customer', 'technician'
        ).order_by('-created_at', '-id')
        technician_id = int_param(self.request, 'technician')
        if technician_id is not None:
            queryset = queryset.filter(technician_id=technician_id)
        return queryset

    @extend_schema(request=ReasonSerializer, responses=None)
    @action(detail=True, methods=['post'])
    def remove(self, request, pk=None):
        return self.run_action(request, services.remove_review, removed=True)


# ═════════════════════════════════════════════
# العمولات
# ═════════════════════════════════════════════
class SupportCommissionViewSet(SupportViewSet):
    """متابعة العمولات + تعليم مدفوعة أو إلغاء المعلّقة."""
    serializer_class = SupportCommissionSerializer
    permission_map = {
        'list': 'view_commissions',
        'retrieve': 'view_commissions',
        'mark_paid': 'manage_commissions',
        'cancel': 'manage_commissions',
    }

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Commission.objects.none()
        queryset = Commission.objects.select_related('order', 'technician').order_by(
            '-created_at', '-id'
        )
        if self.request.query_params.get('status'):
            queryset = queryset.filter(status=self.request.query_params['status'])
        technician_id = int_param(self.request, 'technician')
        if technician_id is not None:
            queryset = queryset.filter(technician_id=technician_id)
        return queryset

    @extend_schema(request=ReasonSerializer, responses=SupportCommissionSerializer)
    @action(detail=True, methods=['post'], url_path='mark-paid')
    def mark_paid(self, request, pk=None):
        return self.run_action(request, services.mark_commission_paid)

    @extend_schema(request=ReasonSerializer, responses=SupportCommissionSerializer)
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        return self.run_action(request, services.cancel_commission)


# ═════════════════════════════════════════════
# سجل المراجعة
# ═════════════════════════════════════════════
class SupportAuditLogViewSet(SupportViewSet):
    """مين عمل إيه، ومتى، وليه."""
    serializer_class = SupportAuditLogSerializer
    permission_map = {'list': 'view_audit_log', 'retrieve': 'view_audit_log'}

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return SupportAuditLog.objects.none()
        queryset = SupportAuditLog.objects.select_related('actor')
        params = self.request.query_params
        if params.get('object_type'):
            queryset = queryset.filter(object_type=params['object_type'])
        if params.get('action'):
            queryset = queryset.filter(action=params['action'])
        for param, field in (('object_id', 'object_id'), ('actor', 'actor_id')):
            value = int_param(self.request, param)
            if value is not None:
                queryset = queryset.filter(**{field: value})
        return queryset
