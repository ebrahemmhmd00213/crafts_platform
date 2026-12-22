from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from accounts.models import User
from .models import Commission
from .permissions import IsAdmin
from .serializers import CommissionSerializer
from .services import mark_commission_paid


class CommissionViewSet(viewsets.ReadOnlyModelViewSet):
    """العمولات للقراءة فقط. تُنشأ عند إنهاء الطلب، وتُدفع عبر mark_paid."""
    serializer_class = CommissionSerializer

    def get_permissions(self):
        if self.action == 'mark_paid':
            return [permissions.IsAuthenticated(), IsAdmin()]
        return [permissions.IsAuthenticated()]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Commission.objects.none()
        user = self.request.user
        base = Commission.objects.select_related('order', 'technician').order_by(
            '-created_at', '-id'
        )
        if user.role == User.Role.TECHNICIAN:
            return base.filter(technician=user)
        if user.role == User.Role.ADMIN or user.is_staff:
            return base.all()
        return base.none()

    @action(detail=True, methods=['post'])
    def mark_paid(self, request, pk=None):
        commission = self.get_object()
        try:
            commission = mark_commission_paid(commission.pk)
        except ValueError as e:
            return Response({'error': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(CommissionSerializer(commission).data)