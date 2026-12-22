from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Commission


def create_commission(order):
    """
    إنشاء عمولة للطلب عند اكتماله. آمن ضد التكرار (idempotent).
    يرفع ValueError إذا كانت البيانات ناقصة.
    """
    if order.final_price is None or order.final_price <= 0:
        raise ValueError('لا يوجد سعر نهائي صالح للطلب')
    if not order.technician_id:
        raise ValueError('لا يوجد فني معيّن للطلب')

    # Decimal(str(...)) يحمي لو حد كتب النسبة float في settings
    rate = Decimal(str(settings.COMMISSION_RATE))
    # تقريب لمنزلتين بقاعدة التقريب المعتادة في الحسابات المالية
    amount = (order.final_price * rate).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

    commission, _ = Commission.objects.get_or_create(
        order=order,
        defaults={'technician_id': order.technician_id, 'amount': amount},
    )
    return commission


def mark_commission_paid(commission_id):
    """pending → paid فقط. يرفع ValueError لو الحالة لا تسمح."""
    with transaction.atomic():
        commission = Commission.objects.select_for_update().get(pk=commission_id)
        if commission.status == Commission.Status.PAID:
            raise ValueError('العمولة مدفوعة بالفعل')
        if commission.status != Commission.Status.PENDING:
            raise ValueError('لا يمكن دفع عمولة ملغاة')
        commission.status = Commission.Status.PAID
        commission.paid_at = timezone.now()
        commission.save(update_fields=['status', 'paid_at', 'updated_at'])
    return commission