from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from orders.models import ServiceOrder

ACTIVE_STATUSES = (ServiceOrder.Status.ASSIGNED, ServiceOrder.Status.IN_PROGRESS)
FINISHED_STATUSES = (ServiceOrder.Status.COMPLETED, ServiceOrder.Status.REVIEWED)


def grace_period():
    return timedelta(hours=getattr(settings, 'CHAT_GRACE_PERIOD_HOURS', 72))


def chat_closes_at(order, conversation):
    """
    وقت انتهاء فترة السماح بعد الإنهاء (قد يكون في الماضي لو انتهت).
    None لو الطلب لسه نشط (مفتوحة بلا موعد)، أو المحادثة مغلقة لسبب تاني.
    """
    if order.technician_id != conversation.technician_id:
        return None
    if order.status in FINISHED_STATUSES and order.completed_at:
        return order.completed_at + grace_period()
    return None


def chat_is_open(order, conversation):
    """هل يُسمح بإرسال رسائل جديدة؟"""
    if order.technician_id != conversation.technician_id:
        return False                      # ملغي أو الفني انسحب أو اتغيّر
    if order.status in ACTIVE_STATUSES:
        return True
    closes_at = chat_closes_at(order, conversation)
    return closes_at is not None and timezone.now() <= closes_at