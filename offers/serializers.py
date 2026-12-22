from rest_framework import serializers
from decimal import Decimal
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from .models import Offer


class OfferSerializer(serializers.ModelSerializer):
    technician_name = serializers.CharField(
        source='technician.username', read_only=True
    )
    technician_rating = serializers.SerializerMethodField()

    class Meta:
        model = Offer
        fields = [
            'id', 'order', 'technician_name', 'technician_rating',
            'price', 'estimated_hours', 'message',
            'is_accepted', 'is_locked', 'created_at',
        ]
        read_only_fields = ['is_accepted', 'is_locked', 'created_at']
        extra_kwargs = {
            'price': {'min_value': Decimal('0.01')},
        }

    @extend_schema_field(OpenApiTypes.FLOAT)
    def get_technician_rating(self, obj):
        profile = getattr(obj.technician, 'tech_profile', None)
        if profile is None or not profile.avg_rating:
            return None
        return profile.avg_rating


    def validate_order(self, order):
            # عند التعديل (PUT/PATCH): الطلب لا يتغير. وبدون هذا الفرع كان كل PUT يفشل
            # لأن العرض الحالي نفسه يُعتبر "عرضاً مكرراً".
            if self.instance is not None:
                if order.pk != self.instance.order_id:
                    raise serializers.ValidationError('لا يمكن نقل العرض إلى طلب آخر')
                return order
    
            user = self.context['request'].user
    
            if user.role != 'technician':
                raise serializers.ValidationError('فقط الفنيون يمكنهم تقديم عروض')
            
            if order.customer_id == user.id:
                raise serializers.ValidationError('لا يمكنك تقديم عرض على طلبك')

            if order.is_deleted:
                raise serializers.ValidationError('الطلب لا يستقبل عروضاً حالياً')
            
            if order.status not in ['open', 'offers_received']:
                raise serializers.ValidationError('الطلب لا يستقبل عروضاً حالياً')
    
            if not order.service_type.is_active:   # ✅ أضف
                raise serializers.ValidationError('نوع الخدمة غير متاح')
            
            if order.service_type_id != user.tech_profile.service_type_id:
                raise serializers.ValidationError('نوع الخدمة لا يطابق تخصصك')
            
            if order.offers.count() >= 5:
                raise serializers.ValidationError('تم الوصول للحد الأقصى (5 عروض)')
            
            if Offer.objects.filter(order=order, technician=user).exists():
                raise serializers.ValidationError('قدمت عرضاً على هذا الطلب مسبقاً')
    
            return order