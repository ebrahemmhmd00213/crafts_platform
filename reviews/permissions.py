from rest_framework import permissions

from accounts.models import User
from accounts.permissions import IsCustomer  # noqa: F401  (بتُستورد من api.py)


class IsReviewOwner(permissions.BasePermission):
    """العميل صاحب التقييم."""
    def has_object_permission(self, request, view, obj):
        return getattr(obj, 'customer_id', None) == request.user.id


class IsAdmin(permissions.BasePermission):
    """مشرف النظام."""
    def has_permission(self, request, view):
        user = request.user
        return bool(
            user and user.is_authenticated
            and (user.role == User.Role.ADMIN or user.is_staff)
        )