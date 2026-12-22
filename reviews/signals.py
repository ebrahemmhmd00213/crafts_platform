from django.db import transaction
from django.db.models import Avg
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from accounts.models import TechnicianProfile
from orders.models import ServiceOrder
from .models import Review


def recalc_technician_rating(technician_id):
    """إعادة حساب متوسط الفني من كل تقييماته (آمنة للتكرار)."""
    with transaction.atomic():
        # قفل بروفايل الفني: تقييمان متزامنان لنفس الفني ينفذان واحدًا بعد الآخر
        profile = (
            TechnicianProfile.objects.select_for_update()
            .filter(user_id=technician_id)
            .first()
        )
        if profile is None:
            return
        avg = Review.objects.filter(technician_id=technician_id).aggregate(
            avg=Avg('stars')
        )['avg']
        profile.avg_rating = round(float(avg), 2) if avg else 0
        profile.save(update_fields=['avg_rating', 'updated_at'])


@receiver(post_save, sender=Review)
def review_saved(sender, instance, created, **kwargs):
    """تقييم جديد: الطلب يبقى مُقيَّم. أي حفظ: نحدّث متوسط الفني."""
    if created:
        ServiceOrder.objects.filter(
            pk=instance.order_id, status=ServiceOrder.Status.COMPLETED
        ).update(status=ServiceOrder.Status.REVIEWED, updated_at=timezone.now())
    recalc_technician_rating(instance.technician_id)


@receiver(post_delete, sender=Review)
def review_deleted(sender, instance, **kwargs):
    # update() مباشرة: لو الطلب نفسه اتحذف (حذف متسلسل) مفيش صف نحفظه
    ServiceOrder.objects.filter(
        pk=instance.order_id, status=ServiceOrder.Status.REVIEWED
    ).update(status=ServiceOrder.Status.COMPLETED, updated_at=timezone.now())
    recalc_technician_rating(instance.technician_id)