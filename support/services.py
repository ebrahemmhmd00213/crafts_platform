"""
إجراءات تصحيح الأخطاء اللي الدعم الفني يقدر ينفّذها.

كل إجراء:
  - بيقفل الصفوف المعنية (select_for_update) بنفس ترتيب باقي المشروع: الطلب الأول
  - بيتحقق من الحالة تحت القفل
  - بيكتب سجل مراجعة (السبب + لقطة قبل التغيير) في نفس الـ transaction:
    التغيير والسجل ينجحوا مع بعض أو يفشلوا مع بعض
  - بيرفع SupportActionError برسالة واضحة لو الإجراء مش مسموح

الإجراءات متعمّد تكون قليلة وآمنة: مفيش تعديل حر لأي حقل، ومفيش حذف لسجلات مالية.
"""
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from commissions.models import Commission
from commissions.services import mark_commission_paid as _mark_commission_paid
from offers.models import Offer
from orders.models import ServiceOrder
from orders.notifications import _send
from reviews.models import Review

from .models import SupportAuditLog

S = ServiceOrder.Status
FORCE_CANCELLABLE = (S.OPEN, S.OFFERS_RECEIVED, S.ASSIGNED, S.IN_PROGRESS)


class SupportActionError(Exception):
    """إجراء غير مسموح في الحالة الحالية (بيتحوّل لـ 400)."""


def write_audit(actor, action, model_name, object_id, reason='', data=None):
    return SupportAuditLog.objects.create(
        actor=actor, action=action, object_type=model_name,
        object_id=object_id, reason=reason, data=data or {},
    )


# ═════════════════════════════════════════════
# الطلبات
# ═════════════════════════════════════════════
def _notify_cancelled(order_id, user_ids):
    for user in User.objects.filter(pk__in=user_ids):
        _send(
            user,
            title='تم إلغاء الطلب',
            body=f'ألغى الدعم الفني الطلب #{order_id}',
            data={'order_id': str(order_id), 'type': 'order_cancelled_by_support'},
        )


def force_cancel_order(order, actor, reason):
    """
    إلغاء طلب عالق أو بيه خطأ (حتى لو شغّال، وده الفرق عن إلغاء العميل).
    مش مسموح لطلب مكتمل أو متقيّم: عليه عمولة وتقييم، وإلغاؤه بيلخبط الحسابات.
    """
    with transaction.atomic():
        locked = ServiceOrder.objects.select_for_update().get(pk=order.pk)
        if locked.status not in FORCE_CANCELLABLE:
            raise SupportActionError(f'لا يمكن إلغاء طلب في الحالة {locked.status}')

        before = {
            'status': locked.status,
            'technician_id': locked.technician_id,
            'final_price': None if locked.final_price is None else str(locked.final_price),
        }
        technician_id = locked.technician_id
        order_id = locked.pk
        recipients = [locked.customer_id] + ([technician_id] if technician_id else [])

        locked.status = S.CANCELLED
        locked.technician = None
        locked.final_price = None
        locked.save(update_fields=['status', 'technician', 'final_price', 'updated_at'])
        locked.offers.update(is_locked=True, updated_at=timezone.now())

        write_audit(actor, 'order.force_cancel', 'serviceorder', order_id, reason, {'before': before})
        transaction.on_commit(lambda: _notify_cancelled(order_id, recipients), robust=True)


# ═════════════════════════════════════════════
# العروض
# ═════════════════════════════════════════════
def remove_offer(offer, actor, reason):
    """حذف عرض مخالف (سبام أو إساءة). العرض المقبول أو المقفول ما يتحذفش."""
    with transaction.atomic():
        order = ServiceOrder.objects.select_for_update().get(pk=offer.order_id)
        locked = Offer.objects.select_for_update().filter(pk=offer.pk).first()
        if locked is None:
            raise SupportActionError('العرض لم يعد موجوداً')
        if locked.is_accepted or locked.is_locked:
            raise SupportActionError('لا يمكن حذف عرض مقبول أو مقفول')

        offer_id = locked.pk
        snapshot = {
            'order_id': locked.order_id,
            'technician_id': locked.technician_id,
            'price': str(locked.price),
            'estimated_hours': locked.estimated_hours,
            'message': locked.message,
        }
        locked.delete()
        # آخر عرض اتحذف: الطلب يرجع مفتوح (نفس منطق حذف الفني لعرضه)
        if order.status == S.OFFERS_RECEIVED and not order.offers.exists():
            order.status = S.OPEN
            order.save(update_fields=['status', 'updated_at'])

        write_audit(actor, 'offer.remove', 'offer', offer_id, reason, {'before': snapshot})


# ═════════════════════════════════════════════
# التقييمات
# ═════════════════════════════════════════════
def remove_review(review, actor, reason):
    """
    حذف تقييم مخالف. الـ signals بترجّع الطلب "مكتمل" وبتعيد حساب متوسط الفني،
    ونص التقييم بيتحفظ في سجل المراجعة (لأنه بيتحذف).
    """
    with transaction.atomic():
        ServiceOrder.objects.select_for_update().get(pk=review.order_id)
        locked = Review.objects.select_for_update().filter(pk=review.pk).first()
        if locked is None:
            raise SupportActionError('التقييم لم يعد موجوداً')

        review_id = locked.pk
        snapshot = {
            'order_id': locked.order_id,
            'customer_id': locked.customer_id,
            'technician_id': locked.technician_id,
            'stars': locked.stars,
            'comment': locked.comment,
        }
        locked.delete()
        write_audit(actor, 'review.remove', 'review', review_id, reason, {'before': snapshot})


# ═════════════════════════════════════════════
# العمولات
# ═════════════════════════════════════════════
def mark_commission_paid(commission, actor, reason):
    """pending ← paid فقط (نفس دالة API الأدمن، مضاف لها سجل المراجعة)."""
    with transaction.atomic():
        try:
            _mark_commission_paid(commission.pk)
        except ValueError as exc:
            raise SupportActionError(str(exc))
        write_audit(
            actor, 'commission.mark_paid', 'commission', commission.pk, reason,
            {'before': {'status': commission.status, 'amount': str(commission.amount)}},
        )


def cancel_commission(commission, actor, reason):
    """إلغاء عمولة معلّقة فقط (المدفوعة سجل مالي لا يُلمس)."""
    with transaction.atomic():
        locked = Commission.objects.select_for_update().get(pk=commission.pk)
        if locked.status != Commission.Status.PENDING:
            raise SupportActionError('يمكن إلغاء العمولة المعلّقة فقط')
        before = {'status': locked.status, 'amount': str(locked.amount)}
        locked.status = Commission.Status.CANCELLED
        locked.save(update_fields=['status', 'updated_at'])
        write_audit(actor, 'commission.cancel', 'commission', locked.pk, reason, {'before': before})
