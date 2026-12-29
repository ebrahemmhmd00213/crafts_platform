from django.conf import settings
from django.db import models

from .teams import PERMISSIONS


class SupportAccess(models.Model):
    """
    موديل بلا جدول (managed = False): وظيفته الوحيدة إنه يشيل صلاحيات الدعم الفني
    المخصّصة، فتظهر في Django admin وتتربط بالـ Groups.
    """

    class Meta:
        managed = False
        default_permissions = ()            # مفيش add/change/delete/view تلقائية
        permissions = list(PERMISSIONS.items())
        verbose_name = 'صلاحية دعم فني'
        verbose_name_plural = 'صلاحيات الدعم الفني'


class SupportAuditLog(models.Model):
    """
    سجل مراجعة: كل إجراء تعديل بيعمله الدعم الفني، وكل قراءة لمحادثة.
    للإضافة فقط: مفيش تعديل ولا حذف (الأثر هو الهدف).
    """
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,           # موظف عليه سجلات: يتوقّف حسابه بدل ما يتحذف
        related_name='support_actions',
    )
    action = models.CharField(max_length=50)            # مثلًا order.force_cancel
    object_type = models.CharField(max_length=30)       # مثلًا serviceorder
    object_id = models.PositiveBigIntegerField()
    reason = models.TextField(blank=True)
    data = models.JSONField(default=dict, blank=True)   # لقطة قبل التغيير
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['object_type', 'object_id']),
            models.Index(fields=['actor', 'created_at']),
        ]

    def __str__(self):
        return f'{self.action} على {self.object_type} #{self.object_id}'

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise RuntimeError('سجل المراجعة للإضافة فقط ولا يُعدَّل')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise RuntimeError('سجل المراجعة لا يُحذف')
