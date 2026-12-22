from rest_framework import serializers
from orders.models import ServiceOrder
from .models import Review


class ReviewSerializer(serializers.ModelSerializer):
    customer_name = serializers.CharField(source='customer.username', read_only=True)
    technician_name = serializers.CharField(source='technician.username', read_only=True)

    class Meta:
        model = Review
        fields = [
            'id', 'order', 'customer_name', 'technician_name',
            'stars', 'comment', 'created_at',
        ]
        read_only_fields = ['created_at']
        extra_kwargs = {'comment': {'max_length': 1000}}

    def validate_order(self, order):

        if self.instance is not None:
            if order.pk != self.instance.order_id:
                raise serializers.ValidationError('لا يمكن نقل التقييم إلى طلب آخر')
            return order

        user = self.context['request'].user

        if order.customer_id != user.id:
            raise serializers.ValidationError('لا يمكنك تقييم طلب ليس لك')
        if order.status == ServiceOrder.Status.REVIEWED or Review.objects.filter(order=order).exists():
            raise serializers.ValidationError('تم تقييم هذا الطلب مسبقاً')
        if order.status != ServiceOrder.Status.COMPLETED:
            raise serializers.ValidationError('لا يمكن تقييم طلب غير مكتمل')
        if not order.technician_id:
            raise serializers.ValidationError('لا يوجد فني معيّن لهذا الطلب')

        return order
        