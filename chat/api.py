from django.db import transaction
from django.db.models import Count, Prefetch, Q
from django.utils import timezone
from drf_spectacular.utils import extend_schema
from rest_framework import mixins, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from orders.models import ServiceOrder
from .models import Conversation, Message
from .notifications import notify_new_message
from .pagination import MessageCursorPagination
from .permissions import IsConversationParticipant
from .serializers import ConversationSerializer, MessageSerializer


class MessageSendThrottle(UserRateThrottle):
    scope = 'chat_send'


class ConversationViewSet(viewsets.ReadOnlyModelViewSet):
    """المحادثات للقراءة فقط: تُنشأ تلقائياً عند قبول العرض."""
    serializer_class = ConversationSerializer
    permission_classes = [permissions.IsAuthenticated, IsConversationParticipant]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Conversation.objects.none()
        user = self.request.user
        # آخر رسالة بـ Prefetch واحد، وغير المقروء بـ annotate: بدل query لكل محادثة
        last_message = Prefetch(
            'messages',
            queryset=Message.objects.select_related('sender').order_by('-created_at', '-id')[:1],
            to_attr='last_message_list',
        )
        return (
            Conversation.objects
            .filter(Q(customer=user) | Q(technician=user))
            .select_related('customer', 'technician', 'order')
            .prefetch_related(last_message)
            .annotate(unread_total=Count(
                'messages',
                filter=Q(messages__is_read=False) & ~Q(messages__sender=user),
            ))
            .order_by('-updated_at', '-id')
        )

    @extend_schema(responses=MessageSerializer(many=True))
    @action(detail=True, methods=['get'])
    def messages(self, request, pk=None):
        """رسائل محادثة (الأحدث أولاً، بترقيم cursor)."""
        conversation = self.get_object()
        queryset = conversation.messages.select_related('sender')

        paginator = MessageCursorPagination()
        page = paginator.paginate_queryset(queryset, request, view=self)

        # نعلّم كمقروءة رسائل الطرف التاني اللي ظهرت في الصفحة دي بس
        unread = {m.id for m in page if m.sender_id != request.user.id and not m.is_read}
        if unread:
            Message.objects.filter(pk__in=unread).update(
                is_read=True, updated_at=timezone.now()
            )
            for m in page:
                if m.id in unread:
                    m.is_read = True

        data = MessageSerializer(
            page, many=True, context=self.get_serializer_context()
        ).data
        return paginator.get_paginated_response(data)


class MessageViewSet(mixins.CreateModelMixin, mixins.ListModelMixin,
                     mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """إرسال وقراءة الرسائل. الرسائل غير قابلة للتعديل أو الحذف (أثر للنزاعات)."""
    serializer_class = MessageSerializer
    pagination_class = MessageCursorPagination
    permission_classes = [permissions.IsAuthenticated]

    def get_throttles(self):
        if self.action == 'create':
            return [MessageSendThrottle()]
        return []

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Message.objects.none()
        user = self.request.user
        queryset = Message.objects.filter(
            Q(conversation__customer=user) | Q(conversation__technician=user)
        ).select_related('sender', 'conversation')

        # ?conversation=<id> لجلب رسائل محادثة واحدة
        conversation_id = self.request.query_params.get('conversation')
        if self.action == 'list' and conversation_id:
            if not conversation_id.isdigit():
                return queryset.none()
            queryset = queryset.filter(conversation_id=conversation_id)
        return queryset

    def perform_create(self, serializer):
        user = self.request.user
        conversation = serializer.validated_data['conversation']

        if user.id not in (conversation.customer_id, conversation.technician_id):
            raise serializers.ValidationError('أنت لست طرفاً في هذه المحادثة')

        with transaction.atomic():
            # نقفل الطلب: يمنع إرسال رسالة في نفس لحظة الإلغاء أو الانسحاب
            order = ServiceOrder.objects.select_for_update().get(pk=conversation.order_id)
            if (
                order.status not in (ServiceOrder.Status.ASSIGNED, ServiceOrder.Status.IN_PROGRESS)
                or order.technician_id != conversation.technician_id
            ):
                raise serializers.ValidationError('المحادثة مغلقة: الطلب غير نشط')

            message = serializer.save(sender=user)
            Conversation.objects.filter(pk=conversation.pk).update(updated_at=timezone.now())
            transaction.on_commit(lambda: notify_new_message(message), robust=True)