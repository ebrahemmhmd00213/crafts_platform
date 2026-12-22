

"""صلاحيات مشتركة لكل التطبيقات (كانت مكررة في orders و offers و reviews)."""
from rest_framework import permissions
from rest_framework.exceptions import PermissionDenied

from .models import TechnicianProfile, User


class IsCustomer(permissions.BasePermission):
    """المستخدم عميل ورقم هاتفه مفعّل."""
    message = 'هذا الإجراء للعملاء فقط'

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.role != User.Role.CUSTOMER:
            return False                      # يرجع message الافتراضي (403)
        if not user.is_phone_verified:
            raise PermissionDenied({
                'error': 'يجب تفعيل رقم هاتفك أولاً',
                'code': 'phone_not_verified',
            })
        return True


class IsTechnician(permissions.BasePermission):
    """المستخدم فني (معتمد أو غير معتمد)."""
    message = 'هذا الإجراء للفنيين فقط'

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.role == User.Role.TECHNICIAN)


class IsApprovedTechnician(permissions.BasePermission):
    """فني معتمد من الإدارة + رقم هاتفه مفعّل."""
    message = 'حسابك كفني غير معتمد بعد، أو رقم هاتفك غير مفعّل'

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.role != User.Role.TECHNICIAN or not user.is_phone_verified:
            return False
        # getattr بدل try/except Exception: لا نبلع الأخطاء البرمجية الحقيقية
        profile = getattr(user, 'tech_profile', None)
        return profile is not None and profile.status == TechnicianProfile.Status.APPROVED
