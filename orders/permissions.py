# orders/permissions.py
from rest_framework import permissions
from accounts.permissions import IsCustomer, IsTechnician
from accounts.models import User





class IsOrderOwner(permissions.BasePermission):
    """العميل مالك الطلب."""
    def has_object_permission(self, request, view, obj):
        return obj.customer_id == request.user.id


class IsAssignedTechnician(permissions.BasePermission):
    """الفني المُعيَّن للطلب."""
    def has_object_permission(self, request, view, obj):
        return obj.technician_id == request.user.id