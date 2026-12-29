from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from accounts.models import User
from chat.models import Conversation, Message
from chat.services import chat_closes_at, chat_is_open
from commissions.models import Commission
from offers.models import Offer
from orders.models import ServiceOrder
from reviews.models import Review

from .models import SupportAuditLog


class UserBriefSerializer(serializers.ModelSerializer):
    """بيانات التواصل اللازمة للمتابعة (الدعم محتاج يكلّم الطرفين)."""
    class Meta:
        model = User
        fields = ['id', 'username', 'phone']
        read_only_fields = fields


class ReasonSerializer(serializers.Serializer):
    """سبب إجباري لأي إجراء تعديل: بيتسجّل في سجل المراجعة."""
    reason = serializers.CharField(min_length=5, max_length=500, trim_whitespace=True)


class SupportOrderSerializer(serializers.ModelSerializer):
    service_type_name = serializers.CharField(source='service_type.name', read_only=True)
    customer = UserBriefSerializer(read_only=True)
    technician = UserBriefSerializer(read_only=True)
    offers_count = serializers.IntegerField(read_only=True)
    commission_status = serializers.SerializerMethodField()

    class Meta:
        model = ServiceOrder
        fields = [
            'id', 'title', 'description', 'status', 'service_type_name',
            'customer', 'technician', 'final_price', 'latitude', 'longitude',
            'offers_count', 'commission_status', 'is_deleted', 'deleted_at',
            'created_at', 'updated_at', 'started_at', 'completed_at',
        ]
        read_only_fields = fields

    @extend_schema_field(OpenApiTypes.STR)
    def get_commission_status(self, obj):
        commission = getattr(obj, 'commission', None)
        return commission.status if commission else None


class SupportOfferSerializer(serializers.ModelSerializer):
    technician = UserBriefSerializer(read_only=True)
    order_status = serializers.CharField(source='order.status', read_only=True)

    class Meta:
        model = Offer
        fields = [
            'id', 'order', 'order_status', 'technician', 'price', 'estimated_hours',
            'message', 'is_accepted', 'is_locked', 'created_at',
        ]
        read_only_fields = fields


class SupportConversationSerializer(serializers.ModelSerializer):
    customer = UserBriefSerializer(read_only=True)
    technician = UserBriefSerializer(read_only=True)
    messages_count = serializers.IntegerField(read_only=True)
    is_open = serializers.SerializerMethodField()
    closes_at = serializers.SerializerMethodField()

    class Meta:
        model = Conversation
        fields = [
            'id', 'order', 'customer', 'technician', 'messages_count',
            'is_open', 'closes_at', 'created_at', 'updated_at',
        ]
        read_only_fields = fields

    @extend_schema_field(OpenApiTypes.BOOL)
    def get_is_open(self, obj):
        return chat_is_open(obj.order, obj)

    @extend_schema_field(OpenApiTypes.DATETIME)
    def get_closes_at(self, obj):
        return chat_closes_at(obj.order, obj)


class SupportMessageSerializer(serializers.ModelSerializer):
    sender = UserBriefSerializer(read_only=True)

    class Meta:
        model = Message
        fields = ['id', 'sender', 'content', 'is_read', 'created_at']
        read_only_fields = fields


class SupportReviewSerializer(serializers.ModelSerializer):
    customer = UserBriefSerializer(read_only=True)
    technician = UserBriefSerializer(read_only=True)

    class Meta:
        model = Review
        fields = ['id', 'order', 'customer', 'technician', 'stars', 'comment', 'created_at']
        read_only_fields = fields


class SupportCommissionSerializer(serializers.ModelSerializer):
    technician = UserBriefSerializer(read_only=True)

    class Meta:
        model = Commission
        fields = ['id', 'order', 'technician', 'amount', 'status', 'paid_at', 'created_at']
        read_only_fields = fields


class SupportAuditLogSerializer(serializers.ModelSerializer):
    actor = UserBriefSerializer(read_only=True)

    class Meta:
        model = SupportAuditLog
        fields = ['id', 'actor', 'action', 'object_type', 'object_id', 'reason', 'data', 'created_at']
        read_only_fields = fields
