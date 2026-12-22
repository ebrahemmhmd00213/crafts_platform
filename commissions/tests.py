"""
اختبارات العمولات.

الملف ده بيغطي كلام الفلوس، فكل اختبار هنا بيمنع خطأ صامت (من غير أي رسالة خطأ):
  - التقريب والحساب
  - منع تكرار العمولة
  - حالات الدفع (pending / paid / cancelled)
  - مين يشوف إيه ومين يقدر يدفع
  - قيود قاعدة البيانات
  - التكامل مع إنهاء الطلب (complete)

التشغيل:
    python manage.py test commissions
    python manage.py test commissions --keepdb      # أسرع في المرات الجاية
"""
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import ServiceType, TechnicianProfile, User
from offers.models import Offer
from orders.models import ServiceOrder

from .models import Commission
from .services import create_commission, mark_commission_paid

_UNSET = object()


# ═════════════════════════════════════════════
# أدوات مشتركة
# ═════════════════════════════════════════════
class FixtureMixin:
    """مستخدمون وطلبات وعمولات جاهزة تستخدمها كل الاختبارات."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.service_type, _ = ServiceType.objects.get_or_create(
                                                    slug='test-plumbing-service',
                                                    defaults={'name': 'test plumbing service'},
                                                )
        cls.customer = cls._user('customer1', '+201000000001', User.Role.CUSTOMER)
        cls.tech_a = cls._user('tech_a', '+201000000002', User.Role.TECHNICIAN)
        cls.tech_b = cls._user('tech_b', '+201000000003', User.Role.TECHNICIAN)
        cls.admin = cls._user('admin1', '+201000000004', User.Role.ADMIN)

    @staticmethod
    def _user(username, phone, role):
        return User.objects.create_user(
            username=username,
            password='Pass12345!',
            phone=phone,
            role=role,
            is_phone_verified=True,
        )

    def make_order(self, price='100.00', technician=_UNSET,
                   status=ServiceOrder.Status.IN_PROGRESS):
        """طلب جديد. technician=None معناها طلب بلا فني، والافتراضي tech_a."""
        if technician is _UNSET:
            technician = self.tech_a
        return ServiceOrder.objects.create(
            customer=self.customer,
            technician=technician,
            title='order',
            service_type=self.service_type,
            final_price=None if price is None else Decimal(price),
            status=status,
        )

    def make_commission(self, technician=None, status=Commission.Status.PENDING,
                        amount='10.00'):
        """عمولة جاهزة على طلب جديد (من غير المرور بـ create_commission)."""
        technician = technician or self.tech_a
        order = self.make_order('100.00', technician)
        return Commission.objects.create(
            order=order,
            technician=technician,
            amount=Decimal(amount),
            status=status,
            paid_at=timezone.now() if status == Commission.Status.PAID else None,
        )


# ═════════════════════════════════════════════
# 1) حساب العمولة
# ═════════════════════════════════════════════
@override_settings(COMMISSION_RATE=Decimal('0.10'))
class CreateCommissionTests(FixtureMixin, TestCase):

    def stored_amount(self, order):
        """نقرأ المبلغ من القاعدة، مش من الكائن اللي في الذاكرة."""
        return Commission.objects.get(order=order).amount

    def test_half_cent_rounds_up(self):
        # 10.05 × 0.10 = 1.0050 (نص قرش بالظبط) ← لازم 1.01 مش 1.00
        order = self.make_order('10.05')
        create_commission(order)
        self.assertEqual(self.stored_amount(order), Decimal('1.01'))

    def test_rounding_cases(self):
        cases = [
            ('100.00', '10.00'),
            ('99.99', '10.00'),      # 9.999  → 10.00
            ('33.33', '3.33'),       # 3.333  → 3.33
            ('10.04', '1.00'),       # 1.004  → 1.00
            ('10.06', '1.01'),       # 1.006  → 1.01
            ('0.05', '0.01'),        # 0.0050 → 0.01
            ('1234.56', '123.46'),   # 123.456 → 123.46
        ]
        for price, expected in cases:
            with self.subTest(price=price):
                order = self.make_order(price)
                create_commission(order)
                self.assertEqual(self.stored_amount(order), Decimal(expected))

    @override_settings(COMMISSION_RATE=0.1)   # float بالغلط في settings
    def test_float_rate_in_settings_does_not_crash(self):
        # Decimal × float بترمي TypeError لولا Decimal(str(rate)) في الخدمة
        order = self.make_order('10.05')
        create_commission(order)
        self.assertEqual(self.stored_amount(order), Decimal('1.01'))

    @override_settings(COMMISSION_RATE=Decimal('0.15'))
    def test_rate_is_read_from_settings(self):
        order = self.make_order('200.00')
        create_commission(order)
        self.assertEqual(self.stored_amount(order), Decimal('30.00'))

    def test_commission_belongs_to_the_orders_technician(self):
        order = self.make_order('100.00', self.tech_b)
        commission = create_commission(order)
        self.assertEqual(commission.technician_id, self.tech_b.id)

    def test_new_commission_is_pending_without_paid_at(self):
        commission = create_commission(self.make_order())
        self.assertEqual(commission.status, Commission.Status.PENDING)
        self.assertIsNone(commission.paid_at)

    # ── منع التكرار ─────────────────────────────
    def test_calling_twice_returns_same_commission(self):
        order = self.make_order()
        first = create_commission(order)
        second = create_commission(order)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Commission.objects.filter(order=order).count(), 1)

    def test_second_call_does_not_recalculate_amount(self):
        order = self.make_order('100.00')
        first = create_commission(order)
        with override_settings(COMMISSION_RATE=Decimal('0.50')):
            second = create_commission(order)
        self.assertEqual(second.pk, first.pk)
        self.assertEqual(self.stored_amount(order), Decimal('10.00'))

    # ── بيانات ناقصة ────────────────────────────
    def test_rejects_missing_zero_or_negative_price(self):
        for bad_price in (None, '0.00', '-5.00'):
            with self.subTest(price=bad_price):
                order = self.make_order(bad_price)
                with self.assertRaises(ValueError):
                    create_commission(order)
                self.assertFalse(Commission.objects.filter(order=order).exists())

    def test_rejects_order_without_technician(self):
        order = self.make_order('100.00', technician=None)
        with self.assertRaises(ValueError):
            create_commission(order)
        self.assertFalse(Commission.objects.filter(order=order).exists())


# ═════════════════════════════════════════════
# 2) دفع العمولة (الخدمة)
# ═════════════════════════════════════════════
class MarkPaidServiceTests(FixtureMixin, TestCase):

    def test_pending_becomes_paid_with_timestamp(self):
        commission = self.make_commission()
        result = mark_commission_paid(commission.pk)
        commission.refresh_from_db()
        self.assertEqual(result.pk, commission.pk)
        self.assertEqual(commission.status, Commission.Status.PAID)
        self.assertIsNotNone(commission.paid_at)

    def test_paying_twice_fails_and_keeps_original_paid_at(self):
        commission = self.make_commission()
        mark_commission_paid(commission.pk)
        commission.refresh_from_db()
        original_paid_at = commission.paid_at

        with self.assertRaises(ValueError):
            mark_commission_paid(commission.pk)

        commission.refresh_from_db()
        self.assertEqual(commission.status, Commission.Status.PAID)
        self.assertEqual(commission.paid_at, original_paid_at)   # لحظة الدفع الأصلية ما اتغيرتش

    def test_cancelled_commission_cannot_be_paid(self):
        commission = self.make_commission(status=Commission.Status.CANCELLED)
        with self.assertRaises(ValueError):
            mark_commission_paid(commission.pk)
        commission.refresh_from_db()
        self.assertEqual(commission.status, Commission.Status.CANCELLED)
        self.assertIsNone(commission.paid_at)


# ═════════════════════════════════════════════
# 3) قيود الموديل وقاعدة البيانات
# ═════════════════════════════════════════════
class CommissionModelTests(FixtureMixin, TestCase):

    def test_paid_commission_requires_paid_at(self):
        # يحتاج قيد paid_requires_paid_at جوه class Meta + migration.
        # لو فشل الاختبار ده، القيد مش متطبق فعليًا.
        order = self.make_order()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Commission.objects.create(
                    order=order,
                    technician=self.tech_a,
                    amount=Decimal('10.00'),
                    status=Commission.Status.PAID,
                    paid_at=None,
                )

    def test_one_commission_per_order(self):
        commission = self.make_commission()
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Commission.objects.create(
                    order=commission.order,
                    technician=self.tech_a,
                    amount=Decimal('5.00'),
                )

    def test_technician_with_commissions_cannot_be_deleted(self):
        self.make_commission(self.tech_a)
        with self.assertRaises(ProtectedError):
            self.tech_a.delete()


# ═════════════════════════════════════════════
# 4) الـ API: الرؤية والصلاحيات والدفع
# ═════════════════════════════════════════════
class CommissionAPITests(FixtureMixin, APITestCase):

    def setUp(self):
        self.comm_a = self.make_commission(self.tech_a)
        self.comm_b = self.make_commission(self.tech_b)
        self.list_url = reverse('commission-list')

    def detail_url(self, commission):
        return reverse('commission-detail', args=[commission.pk])

    def pay_url(self, commission):
        return reverse('commission-mark-paid', args=[commission.pk])

    @staticmethod
    def result_ids(response):
        data = response.data
        results = data['results'] if isinstance(data, dict) and 'results' in data else data
        return {item['id'] for item in results}

    # ── مين يشوف إيه ────────────────────────────
    def test_technician_sees_only_own_commissions(self):
        self.client.force_authenticate(self.tech_a)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.result_ids(response), {self.comm_a.id})

    def test_technician_cannot_open_another_technicians_commission(self):
        self.client.force_authenticate(self.tech_a)
        response = self.client.get(self.detail_url(self.comm_b))
        self.assertEqual(response.status_code, 404)

    def test_admin_sees_all_commissions(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(self.list_url)
        self.assertEqual(self.result_ids(response), {self.comm_a.id, self.comm_b.id})

    def test_customer_sees_no_commissions(self):
        self.client.force_authenticate(self.customer)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.result_ids(response), set())

    def test_anonymous_gets_401(self):
        self.assertEqual(self.client.get(self.list_url).status_code, 401)

    def test_endpoints_are_read_only(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(self.list_url, {}, format='json').status_code, 405)
        for method in ('put', 'patch', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    self.detail_url(self.comm_a), {}, format='json'
                )
                self.assertEqual(response.status_code, 405)

    # ── الدفع ──────────────────────────────────
    def test_admin_can_mark_pending_as_paid(self):
        self.client.force_authenticate(self.admin)
        response = self.client.post(self.pay_url(self.comm_a))
        self.assertEqual(response.status_code, 200, response.data)
        self.comm_a.refresh_from_db()
        self.assertEqual(self.comm_a.status, Commission.Status.PAID)
        self.assertIsNotNone(self.comm_a.paid_at)

    def test_paying_twice_returns_400_and_keeps_paid_at(self):
        self.client.force_authenticate(self.admin)
        self.client.post(self.pay_url(self.comm_a))
        self.comm_a.refresh_from_db()
        original_paid_at = self.comm_a.paid_at

        response = self.client.post(self.pay_url(self.comm_a))
        self.assertEqual(response.status_code, 400)
        self.assertIn('error', response.data)
        self.comm_a.refresh_from_db()
        self.assertEqual(self.comm_a.paid_at, original_paid_at)

    def test_cancelled_commission_returns_400(self):
        cancelled = self.make_commission(status=Commission.Status.CANCELLED)
        self.client.force_authenticate(self.admin)
        response = self.client.post(self.pay_url(cancelled))
        self.assertEqual(response.status_code, 400)
        cancelled.refresh_from_db()
        self.assertEqual(cancelled.status, Commission.Status.CANCELLED)

    def test_technician_cannot_mark_own_commission_as_paid(self):
        self.client.force_authenticate(self.tech_a)
        response = self.client.post(self.pay_url(self.comm_a))
        self.assertEqual(response.status_code, 403)
        self.comm_a.refresh_from_db()
        self.assertEqual(self.comm_a.status, Commission.Status.PENDING)

    def test_customer_cannot_mark_as_paid(self):
        self.client.force_authenticate(self.customer)
        response = self.client.post(self.pay_url(self.comm_a))
        self.assertIn(response.status_code, (403, 404))
        self.comm_a.refresh_from_db()
        self.assertEqual(self.comm_a.status, Commission.Status.PENDING)


# ═════════════════════════════════════════════
# 5) التكامل: إنهاء الطلب بيعمل عمولة واحدة بالسعر الصح
# ═════════════════════════════════════════════
@override_settings(COMMISSION_RATE=Decimal('0.10'))
class CompleteOrderIntegrationTests(FixtureMixin, APITestCase):

    def setUp(self):
        TechnicianProfile.objects.create(
            user=self.tech_a,
            service_type=self.service_type,
            id_document='ids/test.jpg',
            photo='photos/test.jpg',
            status=TechnicianProfile.Status.APPROVED,
        )
        # الطلب شغال، والسعر لسه ما اتحطش (بيتاخد من العرض المقبول)
        self.order = self.make_order(price=None, technician=self.tech_a)
        self.offer = Offer.objects.create(
            order=self.order,
            technician=self.tech_a,
            price=Decimal('250.00'),
            estimated_hours=2,
            is_accepted=True,
            is_locked=True,
        )
        self.url = reverse('order-complete', args=[self.order.pk])
        self.client.force_authenticate(self.tech_a)

    def test_complete_creates_one_commission_from_offer_price(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200, response.data)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ServiceOrder.Status.COMPLETED)
        self.assertEqual(self.order.final_price, Decimal('250.00'))

        commission = Commission.objects.get(order=self.order)
        self.assertEqual(commission.amount, Decimal('25.00'))
        self.assertEqual(commission.technician_id, self.tech_a.id)
        self.assertEqual(commission.status, Commission.Status.PENDING)

    def test_completing_twice_does_not_duplicate_commission(self):
        self.client.post(self.url)
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Commission.objects.filter(order=self.order).count(), 1)

    def test_failed_commission_rolls_back_the_whole_completion(self):
        # سعر صفر ← create_commission ترمي ValueError ← لازم الإنهاء كله يتلغي
        Offer.objects.filter(pk=self.offer.pk).update(price=Decimal('0.00'))

        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 400)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ServiceOrder.Status.IN_PROGRESS)
        self.assertIsNone(self.order.final_price)
        self.assertFalse(Commission.objects.filter(order=self.order).exists())
