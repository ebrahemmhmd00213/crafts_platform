from django.db.models.signals import pre_save
from django.dispatch import receiver

from accounts.models import User


@receiver(pre_save, sender=User)
def support_users_never_get_admin_flags(sender, instance, **kwargs):
    """
    باقي المشروع بيعتبر is_staff أدمن كامل (الطلبات والعروض والعمولات والتقييمات).
    فموظف الدعم لازم ما يبقاش is_staff ولا superuser أبدًا: صلاحياته كلها بتيجي من
    فريقه (Group) عبر /api/support/، وكل إجراء بيتسجّل.
    """
    if instance.role == User.Role.SUPPORT:
        instance.is_staff = False
        instance.is_superuser = False
