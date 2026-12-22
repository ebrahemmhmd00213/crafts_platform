from django.db.models import Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from .models import Conversation, Message
from .services import chat_closes_at, chat_is_open


class MessageSerializer(serializers.ModelSerializer):
    sender_name = serializers.CharField(source='sender.username', read_only=True)

    class Meta:
        model = Message
        fields = ['id', 'conversation', 'sender_name', 'content', 'is_read', 'created_at']
        read_only_fields = ['sender_name', 'is_read', 'created_at']
        extra_kwargs = {'content': {'max_length': 2000}}

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get('request')
        if request and request.user.is_authenticated:
            # المستخدم يختار فقط من محادثاته هو
            fields['conversation'].queryset = Conversation.objects.filter(
                Q(customer=request.user) | Q(technician=request.user)
            )
        return fields


class ConversationSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.username', read_only=True)
    technician_name = serializers.CharField(source='technician.username', read_only=True)
    last_message = serializers.SerializerMethodField()
    unread_count = serializers.SerializerMethodField()
    is_open = serializers.SerializerMethodField()
    closes_at = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = [
            'id', 'order', 'customer_name', 'technician_name',
            'last_message', 'unread_count', 'is_open', 'closes_at',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['created_at', 'updated_at']

    @extend_schema_field(MessageSerializer(allow_null=True))
    def get_last_message(self, obj):
        cached = getattr(obj, 'last_message_list', None)     # من الـ Prefetch
        if cached is not None:
            last = cached[0] if cached else None
        else:
            last = obj.messages.select_related('sender').order_by('-created_at', '-id').first()
        return MessageSerializer(last, context=self.context).data if last else None

    @extend_schema_field(OpenApiTypes.INT)
    def get_unread_count(self, obj):
        annotated = getattr(obj, 'unread_total', None)       # من الـ annotate
        if annotated is not None:
            return annotated
        user = self.context['request'].user
        return obj.messages.filter(is_read=False).exclude(sender=user).count()
    
    
    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_open(self, obj):
        return chat_is_open(obj.order, obj)

    @extend_schema_field(OpenApiTypes.DATETIME)
    def get_closes_at(self, obj):
        # null أثناء الطلب النشط (مفتوحة بلا موعد انتهاء)
        return chat_closes_at(obj.order, obj)