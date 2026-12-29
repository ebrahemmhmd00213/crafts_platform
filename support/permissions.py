from rest_framework import permissions

from accounts.models import User


def has_support_perm(user, codename):
    """
    مين يقدر ينفّذ إجراء دعم فني:
      - أدمن / superuser: دايمًا
      - موظف دعم (role = support): لو فريقه (Group) فيه الصلاحية دي
    الدور شرط مع الـ Group: عميل أو فني اتضاف بالغلط لفريق دعم ما ياخدش أي صلاحية.
    """
    if not (user and user.is_authenticated and user.is_active):
        return False
    if user.is_superuser or user.role == User.Role.ADMIN:
        return True
    return user.role == User.Role.SUPPORT and user.has_perm(f'support.{codename}')


class SupportPermission(permissions.BasePermission):
    """
    كل ViewSet بيعرّف permission_map = {'اسم الإجراء': 'اسم الصلاحية'}.
    أي إجراء مش مذكور في الخريطة مرفوض (الافتراضي هو المنع).
    """
    message = 'ليس لديك صلاحية الدعم الفني لهذا الإجراء'

    def has_permission(self, request, view):
        permission_map = getattr(view, 'permission_map', {})
        codename = permission_map.get(getattr(view, 'action', None))
        return bool(codename) and has_support_perm(request.user, codename)
