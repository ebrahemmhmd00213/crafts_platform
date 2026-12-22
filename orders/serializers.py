# orders/serializers.py
from rest_framework import serializers
from .models import ServiceOrder, OrderImage
from accounts.models import User


class OrderImageSerializer(serializers.ModelSerializer):
    class Meta:
        model = OrderImage
        fields = ['id', 'image']


class ServiceOrderSerializer(serializers.ModelSerializer):
    service_type_name = serializers.CharField(source='service_type.name', read_only=True)
    images = OrderImageSerializer(many=True, read_only=True)

    class Meta:
        model = ServiceOrder
        fields = [
            'id', 'title', 'description', 'service_type', 'service_type_name',
            'latitude', 'longitude', 'status',
            'customer', 'technician', 'final_price',
            'created_at', 'images',
        
        ]
        read_only_fields = [      
            'customer', 'technician', 'status',
            'final_price', 'created_at',
        ]
        extra_kwargs = {
                    'latitude': {'required': True, 'allow_null': False,
                                 'min_value': -90, 'max_value': 90},
                    'longitude': {'required': True, 'allow_null': False,
                                  'min_value': -180, 'max_value': 180},
                }

    def validate_service_type(self, value):
        if not value.is_active:
            raise serializers.ValidationError('نوع الخدمة غير متاح')
        return value

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get('request')
        user = getattr(request, 'user', None)

        # الفني اللي مش معيَّن على الطلب يشوف موقعًا تقريبيًا فقط (~1 كم)
        if (
            user is not None
            and user.is_authenticated
            and user.role == User.Role.TECHNICIAN
            and instance.technician_id != user.id
        ):
            for field in ('latitude', 'longitude'):
                if data.get(field) is not None:
                    data[field] = round(data[field], 2)
        return data


class CompleteOrderSerializer(serializers.Serializer):
    """Serializer للتحقق من final_price عند إكمال الطلب."""
    final_price = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=0
    )