"""
اختبارات الدعم الفني.

الفكرة الأساسية: كل فريق يشوف ويعدّل مجاله بس، وكل تعديل بسبب ومسجّل، وموظف
الدعم ما يقدرش يستغل الـ endpoints القديمة عشان يتخطى الصلاحيات أو التسجيل.

  1) فرق الدعم وصلاحياتها (setup_support_groups)
  2) مصفوفة الوصول: مين يدخل أي endpoint
  3) المتابعة: البيانات والفلاتر
  4) الإجراءات: الطلبات، العروض، التقييمات، العمولات (السبب، السجل، الحالات)
  5) المحادثات: القراءة بتتسجّل ومش بتعلّم "مقروء"
  6) سجل المراجعة
  7) العزل: الـ endpoints القديمة، التسجيل، ومنع علامات الأدمن

التشغيل:
    python manage.py test support
    python manage.py test support --keepdb --buffer

اختبارات متعلّم عليها "محتاج ..." بتفشل لحد ما التعديل المذكور يتطبّق.
"""
import io
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import Group, Permission
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import ServiceType, TechnicianProfile, User
from chat.models import Conversation, Message
from commissions.models import Commission
from offers.models import Offer
from orders.models import ServiceOrder
from reviews.models import Review

from .models import SupportAuditLog
from .permissions import has_support_perm
from .teams import PERMISSIONS, TEAMS

S = ServiceOrder.Status
FAST_HASHER = ['django.contrib.auth.hashers.MD5PasswordHasher']
LOCMEM = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'support-tests',
    }
}
REASON = {'reason': 'عميل اشتكى وتم التأكد من الخطأ'}
SEND = 'support.services._send'


# ═════════════════════════════════════════════
# أدوات مشتركة
# ═════════════════════════════════════════════
class FixtureMixin:
    """عملاء وفنيين وأدمن، وموظف دعم لكل فريق، وأمثلة على الأدوار الغلط."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        call_command('setup_support_groups', stdout=io.StringIO())
        cls.service_type, _ = ServiceType.objects.get_or_create(
            slug='test-support-service', defaults={'name': 'test support service'},
        )
        cls.customer = cls._user('sp_customer1', '+201000001301', User.Role.CUSTOMER)
        cls.customer2 = cls._user('sp_customer2', '+201000001302', User.Role.CUSTOMER)
        cls.tech = cls._user('sp_tech1', '+201000001303', User.Role.TECHNICIAN)
        cls.tech2 = cls._user('sp_tech2', '+201000001304', User.Role.TECHNICIAN)
        for technician in (cls.tech, cls.tech2):
            TechnicianProfile.objects.create(
                user=technician, service_type=cls.service_type,
                id_document='ids/t.jpg', photo='photos/t.jpg',
                status=TechnicianProfile.Status.APPROVED,
            )
        cls.admin = cls._user('sp_admin', '+201000001305', User.Role.ADMIN)

        cls.viewer = cls._agent('sp_viewer', '+201000001311', 'support_viewer')
        cls.orders_agent = cls._agent('sp_orders', '+201000001312', 'support_orders')
        cls.offers_agent = cls._agent('sp_offers', '+201000001313', 'support_offers')
        cls.chat_agent = cls._agent('sp_chat', '+201000001314', 'support_chat')
        cls.reviews_agent = cls._agent('sp_reviews', '+201000001315', 'support_reviews')
        cls.commissions_agent = cls._agent('sp_commissions', '+201000001316', 'support_commissions')
        cls.lead = cls._agent('sp_lead', '+201000001317', 'support_lead')
        cls.no_group = cls._agent('sp_nogroup', '+201000001318')
        # عميل اتضاف لفريق دعم بالغلط: الدور شرط مع الفريق
        cls.customer_in_group = cls._user('sp_cust_group', '+201000001319', User.Role.CUSTOMER)
        cls.customer_in_group.groups.set(Group.objects.filter(name='support_lead'))

    @classmethod
    def _user(cls, username, phone, role, **extra):
        return User.objects.create_user(
            username=username, password='Pass12345!', phone=phone,
            role=role, is_phone_verified=True, **extra,
        )

    @classmethod
    def _agent(cls, username, phone, *groups):
        user = cls._user(username, phone, User.Role.SUPPORT)
        user.groups.set(Group.objects.filter(name__in=groups))
        return user

    @classmethod
    def make_order(cls, status=S.OPEN, customer=None, technician=None, **extra):
        return ServiceOrder.objects.create(
            customer=customer or cls.customer, technician=technician,
            title='order', service_type=cls.service_type,
            latitude=31.04, longitude=31.38, status=status, **extra,
        )

    @classmethod
    def make_offer(cls, order, technician, price='250.00', accepted=False, locked=False):
        return Offer.objects.create(
            order=order, technician=technician, price=Decimal(price), estimated_hours=2,
            is_accepted=accepted, is_locked=accepted or locked,
        )

    @classmethod
    def make_commission(cls, status=Commission.Status.PENDING):
        order = cls.make_order(S.COMPLETED, technician=cls.tech, final_price=Decimal('250.00'))
        return Commission.objects.create(
            order=order, technician=cls.tech, amount=Decimal('25.00'), status=status,
            paid_at=timezone.now() if status == Commission.Status.PAID else None,
        )

    @staticmethod
    def result_ids(response):
        return {item['id'] for item in response.data['results']}


# ═════════════════════════════════════════════
# 1) فرق الدعم وصلاحياتها
# ═════════════════════════════════════════════
class TeamSetupTests(TestCase):

    def setUp(self):
        call_command('setup_support_groups', stdout=io.StringIO())

    @staticmethod
    def codenames(group_name):
        group = Group.objects.get(name=group_name)
        return set(group.permissions.values_list('codename', flat=True))

    def test_each_team_gets_exactly_its_permissions(self):
        for name, codenames in TEAMS.items():
            with self.subTest(team=name):
                self.assertEqual(self.codenames(name), set(codenames))

    def test_permission_holder_model_has_only_the_custom_permissions(self):
        # default_permissions = () يعني مفيش add/change/delete/view تلقائية على SupportAccess
        actual = set(
            Permission.objects.filter(
                content_type__app_label='support', content_type__model='supportaccess',
            ).values_list('codename', flat=True)
        )
        self.assertEqual(actual, set(PERMISSIONS))

    def test_no_team_gets_the_audit_logs_default_model_permissions(self):
        # add/change/delete/view_supportauditlog موجودة تلقائيًا بس ملهاش أي استخدام:
        # السجل بيتقرا عبر view_audit_log فقط
        granted = set(
            Permission.objects.filter(group__name__in=TEAMS, content_type__app_label='support')
            .values_list('codename', flat=True)
        )
        self.assertEqual(granted, set(PERMISSIONS))

    def test_lead_has_every_permission_and_viewer_has_no_management_rights(self):
        self.assertEqual(self.codenames('support_lead'), set(PERMISSIONS))
        for codename in self.codenames('support_viewer'):
            self.assertTrue(codename.startswith('view_'), codename)
        self.assertNotIn('view_audit_log', self.codenames('support_viewer'))

    def test_each_domain_team_cannot_manage_other_domains(self):
        self.assertEqual(self.codenames('support_chat'), {'view_chat'})
        self.assertNotIn('manage_commissions', self.codenames('support_orders'))
        self.assertNotIn('manage_orders', self.codenames('support_commissions'))

    def test_command_is_safe_to_repeat_and_repairs_manual_changes(self):
        group = Group.objects.get(name='support_orders')
        group.permissions.add(Permission.objects.get(codename='manage_commissions'))
        group.permissions.remove(Permission.objects.get(codename='view_orders'))

        call_command('setup_support_groups', stdout=io.StringIO())
        call_command('setup_support_groups', stdout=io.StringIO())

        self.assertEqual(self.codenames('support_orders'), set(TEAMS['support_orders']))
        self.assertEqual(Group.objects.filter(name__in=TEAMS).count(), len(TEAMS))


# ═════════════════════════════════════════════
# 2) مصفوفة الوصول
# ═════════════════════════════════════════════
@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class AccessMatrixTests(FixtureMixin, APITestCase):

    ENDPOINTS = {
        'orders': 'support-order-list',
        'offers': 'support-offer-list',
        'conversations': 'support-conversation-list',
        'reviews': 'support-review-list',
        'commissions': 'support-commission-list',
        'audit': 'support-audit-list',
    }
    EVERYTHING = set(ENDPOINTS)
    ACCESS = {
        'viewer': EVERYTHING - {'audit'},
        'orders_agent': {'orders'},
        'offers_agent': {'offers'},
        'chat_agent': {'conversations'},
        'reviews_agent': {'reviews'},
        'commissions_agent': {'commissions'},
        'lead': EVERYTHING,
        'admin': EVERYTHING,
        # مرفوضين
        'no_group': set(),
        'customer_in_group': set(),
        'customer': set(),
        'tech': set(),
    }

    def test_each_user_reaches_only_the_endpoints_of_their_team(self):
        for user_name, allowed in self.ACCESS.items():
            user = getattr(self, user_name)
            for endpoint, url_name in self.ENDPOINTS.items():
                with self.subTest(user=user_name, endpoint=endpoint):
                    self.client.force_authenticate(user)
                    expected = 200 if endpoint in allowed else 403
                    self.assertEqual(self.client.get(reverse(url_name)).status_code, expected)

    def test_anonymous_gets_401_everywhere(self):
        for endpoint, url_name in self.ENDPOINTS.items():
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.client.get(reverse(url_name)).status_code, 401)

    def test_deactivated_support_user_loses_access(self):
        user = User.objects.get(pk=self.lead.pk)
        user.is_active = False
        user.save()
        self.assertFalse(has_support_perm(user, 'view_orders'))

    def test_endpoints_are_read_only_without_an_explicit_action(self):
        self.client.force_authenticate(self.lead)
        order = self.make_order()
        self.assertIn(self.client.post(reverse('support-order-list'), {}, format='json').status_code,
                      (403, 405))
        detail = reverse('support-order-detail', args=[order.pk])
        for method in ('put', 'patch', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(detail, {'title': 'x'}, format='json')
                self.assertIn(response.status_code, (403, 405))
        self.assertEqual(ServiceOrder.objects.get(pk=order.pk).title, 'order')


# ═════════════════════════════════════════════
# 3) المتابعة
# ═════════════════════════════════════════════
@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class FollowUpTests(FixtureMixin, APITestCase):

    def setUp(self):
        self.o_open = self.make_order(S.OPEN)
        self.o_assigned = self.make_order(
            S.ASSIGNED, customer=self.customer2, technician=self.tech, final_price=Decimal('250.00'))
        self.o_deleted = self.make_order(S.OPEN, is_deleted=True)

    def get(self, user, url_name, params=None, args=None):
        self.client.force_authenticate(user)
        return self.client.get(reverse(url_name, args=args), params or {})

    def test_orders_list_includes_everything_with_contact_details(self):
        response = self.get(self.orders_agent, 'support-order-list')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.result_ids(response), {self.o_open.id, self.o_assigned.id, self.o_deleted.id})
        item = next(o for o in response.data['results'] if o['id'] == self.o_assigned.id)
        self.assertEqual(item['customer']['phone'], self.customer2.phone)
        self.assertEqual(item['technician']['phone'], self.tech.phone)
        self.assertEqual(item['final_price'], '250.00')
        self.assertTrue(
            next(o for o in response.data['results'] if o['id'] == self.o_deleted.id)['is_deleted'])

    def test_orders_can_be_filtered_and_searched(self):
        cases = [
            ({'status': 'assigned'}, {self.o_assigned.id}),
            ({'is_deleted': 'true'}, {self.o_deleted.id}),
            ({'is_deleted': 'false'}, {self.o_open.id, self.o_assigned.id}),
            ({'customer': self.customer2.pk}, {self.o_assigned.id}),
            ({'technician': self.tech.pk}, {self.o_assigned.id}),
            ({'search': self.customer2.phone}, {self.o_assigned.id}),
            ({'search': self.tech.username}, {self.o_assigned.id}),
            ({'customer': 'abc'}, {self.o_open.id, self.o_assigned.id, self.o_deleted.id}),
        ]
        for params, expected in cases:
            with self.subTest(params=params):
                response = self.get(self.viewer, 'support-order-list', params)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.result_ids(response), expected)

    def test_deleted_order_can_be_opened(self):
        response = self.get(self.orders_agent, 'support-order-detail', args=[self.o_deleted.pk])
        self.assertEqual(response.status_code, 200)

    def test_order_shows_offers_count_and_commission_status(self):
        self.make_offer(self.o_open, self.tech)
        self.make_offer(self.o_open, self.tech2)
        commission = self.make_commission()
        data = self.get(self.viewer, 'support-order-detail', args=[self.o_open.pk]).data
        self.assertEqual(data['offers_count'], 2)
        self.assertIsNone(data['commission_status'])
        data = self.get(self.viewer, 'support-order-detail', args=[commission.order_id]).data
        self.assertEqual(data['commission_status'], 'pending')

    def test_orders_list_query_count_does_not_grow(self):
        self.client.force_authenticate(self.orders_agent)
        # تسخين: أول request بيحمّل صلاحيات الموظف من القاعدة (queries زيادة مرة واحدة بس)
        self.client.get(reverse('support-order-list'))

        def count_queries():
            with CaptureQueriesContext(connection) as context:
                response = self.client.get(reverse('support-order-list'))
            self.assertEqual(response.status_code, 200)
            return len(context)

        baseline = count_queries()
        for _ in range(4):
            order = self.make_order(S.ASSIGNED, technician=self.tech)
            self.make_offer(order, self.tech)
        self.assertEqual(count_queries(), baseline)

    def test_offers_reviews_and_commissions_lists(self):
        offer = self.make_offer(self.o_open, self.tech)
        commission = self.make_commission(Commission.Status.PAID)
        self.assertEqual(
            self.result_ids(self.get(self.offers_agent, 'support-offer-list',
                                     {'order': self.o_open.pk})), {offer.id})
        self.assertEqual(
            self.result_ids(self.get(self.commissions_agent, 'support-commission-list',
                                     {'status': 'paid'})), {commission.id})
        self.assertEqual(
            self.result_ids(self.get(self.commissions_agent, 'support-commission-list',
                                     {'status': 'pending'})), set())
        order = self.make_order(S.COMPLETED, technician=self.tech)
        review = Review.objects.create(
            order=order, customer=self.customer, technician=self.tech, stars=4, comment='كويس')
        self.assertEqual(
            self.result_ids(self.get(self.reviews_agent, 'support-review-list')), {review.id})

    def test_conversations_show_status_and_message_count(self):
        conversation = Conversation.objects.create(
            order=self.o_assigned, customer=self.customer2, technician=self.tech)
        Message.objects.create(conversation=conversation, sender=self.tech, content='أنا جاي')
        item = self.get(self.chat_agent, 'support-conversation-list').data['results'][0]
        self.assertEqual(item['messages_count'], 1)
        self.assertTrue(item['is_open'])
        self.assertEqual(item['customer']['id'], self.customer2.id)


# ═════════════════════════════════════════════
# 4) الإجراءات
# ═════════════════════════════════════════════
@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class ActionTestBase(FixtureMixin, APITestCase):

    def post(self, user, url_name, obj, data=None):
        self.client.force_authenticate(user)
        payload = REASON if data is None else data
        return self.client.post(reverse(url_name, args=[obj.pk]), payload, format='json')

    def audit(self):
        return SupportAuditLog.objects.get()


class ForceCancelOrderTests(ActionTestBase):

    def force_cancel(self, order, user=None, data=None):
        return self.post(user or self.orders_agent, 'support-order-force-cancel', order, data)

    def test_assigned_order_is_cancelled_and_everything_is_released(self):
        order = self.make_order(S.ASSIGNED, technician=self.tech, final_price=Decimal('250.00'))
        accepted = self.make_offer(order, self.tech, accepted=True)
        other = self.make_offer(order, self.tech2, '300.00')

        response = self.force_cancel(order)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'cancelled')

        order.refresh_from_db()
        self.assertEqual(order.status, S.CANCELLED)
        self.assertIsNone(order.technician_id)
        self.assertIsNone(order.final_price)
        for offer in (accepted, other):
            offer.refresh_from_db()
            self.assertTrue(offer.is_locked)

    def test_action_is_written_to_the_audit_log_with_a_snapshot(self):
        order = self.make_order(S.IN_PROGRESS, technician=self.tech, final_price=Decimal('250.00'))
        self.force_cancel(order)
        entry = self.audit()
        self.assertEqual(entry.actor_id, self.orders_agent.id)
        self.assertEqual(entry.action, 'order.force_cancel')
        self.assertEqual(entry.object_type, 'serviceorder')
        self.assertEqual(entry.object_id, order.pk)
        self.assertEqual(entry.reason, REASON['reason'])
        self.assertEqual(entry.data['before'], {
            'status': 'in_progress', 'technician_id': self.tech.id, 'final_price': '250.00',
        })

    def test_both_parties_are_notified_after_commit(self):
        order = self.make_order(S.ASSIGNED, technician=self.tech)
        with mock.patch(SEND) as mock_send:
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.force_cancel(order).status_code, 200)
        recipients = {call.args[0].pk for call in mock_send.call_args_list}
        self.assertEqual(recipients, {self.customer.pk, self.tech.pk})

    def test_unassigned_order_notifies_only_the_customer(self):
        order = self.make_order(S.OPEN)
        with mock.patch(SEND) as mock_send:
            with self.captureOnCommitCallbacks(execute=True):
                self.force_cancel(order)
        self.assertEqual({c.args[0].pk for c in mock_send.call_args_list}, {self.customer.pk})

    def test_notification_failure_does_not_undo_the_cancellation(self):
        order = self.make_order(S.ASSIGNED, technician=self.tech)
        with mock.patch(SEND, side_effect=RuntimeError('fcm down')):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.force_cancel(order)
        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, S.CANCELLED)

    def test_only_unfinished_orders_can_be_cancelled(self):
        for status in (S.OPEN, S.OFFERS_RECEIVED, S.ASSIGNED, S.IN_PROGRESS):
            with self.subTest(status=status):
                order = self.make_order(status, technician=self.tech)
                self.assertEqual(self.force_cancel(order).status_code, 200)
        self.assertEqual(SupportAuditLog.objects.count(), 4)
        for status in (S.COMPLETED, S.REVIEWED, S.CANCELLED):
            with self.subTest(status=status):
                order = self.make_order(status, technician=self.tech)
                self.assertEqual(self.force_cancel(order).status_code, 400)
                self.assertEqual(ServiceOrder.objects.get(pk=order.pk).status, status)
        self.assertEqual(SupportAuditLog.objects.count(), 4)      # الرفض ما اتسجّلش كتغيير

    def test_reason_is_mandatory(self):
        order = self.make_order(S.ASSIGNED, technician=self.tech)
        for data in ({}, {'reason': ''}, {'reason': 'x'}, {'reason': '   '}, {'reason': 'x' * 501}):
            with self.subTest(data=data):
                self.assertEqual(self.force_cancel(order, data=data).status_code, 400)
        self.assertEqual(ServiceOrder.objects.get(pk=order.pk).status, S.ASSIGNED)
        self.assertFalse(SupportAuditLog.objects.exists())

    def test_only_teams_with_manage_orders_can_cancel(self):
        order = self.make_order(S.ASSIGNED, technician=self.tech)
        denied = (self.viewer, self.offers_agent, self.chat_agent, self.reviews_agent,
                  self.commissions_agent, self.no_group, self.customer_in_group,
                  self.customer, self.tech)
        for user in denied:
            with self.subTest(user=user.username):
                self.assertEqual(self.force_cancel(order, user).status_code, 403)
        self.assertEqual(ServiceOrder.objects.get(pk=order.pk).status, S.ASSIGNED)
        for user in (self.orders_agent, self.lead):
            with self.subTest(allowed=user.username):
                fresh = self.make_order(S.ASSIGNED, technician=self.tech)
                self.assertEqual(self.force_cancel(fresh, user).status_code, 200)

    def test_unknown_order_returns_404(self):
        self.client.force_authenticate(self.orders_agent)
        url = reverse('support-order-force-cancel', args=[999999])
        self.assertEqual(self.client.post(url, REASON, format='json').status_code, 404)


class RemoveOfferTests(ActionTestBase):

    def remove(self, offer, user=None, data=None):
        return self.post(user or self.offers_agent, 'support-offer-remove', offer, data)

    def test_pending_offer_is_removed_and_logged(self):
        order = self.make_order(S.OFFERS_RECEIVED)
        offer = self.make_offer(order, self.tech, '250.00')
        response = self.remove(offer)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(Offer.objects.filter(pk=offer.pk).exists())
        entry = self.audit()
        self.assertEqual(entry.action, 'offer.remove')
        self.assertEqual(entry.object_id, offer.pk)
        self.assertEqual(entry.data['before']['price'], '250.00')
        self.assertEqual(entry.data['before']['technician_id'], self.tech.id)

    def test_removing_the_last_offer_reopens_the_order(self):
        order = self.make_order(S.OFFERS_RECEIVED)
        first = self.make_offer(order, self.tech)
        second = self.make_offer(order, self.tech2)
        self.remove(first)
        self.assertEqual(ServiceOrder.objects.get(pk=order.pk).status, S.OFFERS_RECEIVED)
        self.remove(second)
        self.assertEqual(ServiceOrder.objects.get(pk=order.pk).status, S.OPEN)

    def test_accepted_or_locked_offers_cannot_be_removed(self):
        order = self.make_order(S.ASSIGNED, technician=self.tech)
        accepted = self.make_offer(order, self.tech, accepted=True)
        locked = self.make_offer(order, self.tech2, locked=True)
        for offer in (accepted, locked):
            with self.subTest(offer=offer.pk):
                self.assertEqual(self.remove(offer).status_code, 400)
                self.assertTrue(Offer.objects.filter(pk=offer.pk).exists())
        self.assertFalse(SupportAuditLog.objects.exists())

    def test_reason_and_permission_are_required(self):
        order = self.make_order(S.OFFERS_RECEIVED)
        offer = self.make_offer(order, self.tech)
        self.assertEqual(self.remove(offer, data={'reason': 'x'}).status_code, 400)
        for user in (self.viewer, self.orders_agent, self.commissions_agent,
                     self.customer, self.tech, self.customer_in_group):
            with self.subTest(user=user.username):
                self.assertEqual(self.remove(offer, user).status_code, 403)
        self.assertTrue(Offer.objects.filter(pk=offer.pk).exists())


class RemoveReviewTests(ActionTestBase):

    def setUp(self):
        self.order = self.make_order(S.COMPLETED, technician=self.tech)
        self.review = Review.objects.create(
            order=self.order, customer=self.customer, technician=self.tech,
            stars=1, comment='كلام مسيء')

    def remove(self, user=None, data=None):
        return self.post(user or self.reviews_agent, 'support-review-remove', self.review, data)

    def test_removal_restores_the_order_and_the_technicians_average(self):
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, S.REVIEWED)
        self.assertEqual(TechnicianProfile.objects.get(user=self.tech).avg_rating, 1.0)

        response = self.remove()
        self.assertEqual(response.status_code, 200, response.data)

        self.assertFalse(Review.objects.exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, S.COMPLETED)
        self.assertEqual(TechnicianProfile.objects.get(user=self.tech).avg_rating, 0)

    def test_deleted_text_is_kept_in_the_audit_log(self):
        self.remove()
        entry = self.audit()
        self.assertEqual(entry.action, 'review.remove')
        self.assertEqual(entry.data['before']['comment'], 'كلام مسيء')
        self.assertEqual(entry.data['before']['stars'], 1)
        self.assertEqual(entry.data['before']['customer_id'], self.customer.id)

    def test_reason_and_permission_are_required(self):
        self.assertEqual(self.remove(data={}).status_code, 400)
        for user in (self.viewer, self.orders_agent, self.chat_agent, self.customer, self.tech):
            with self.subTest(user=user.username):
                self.assertEqual(self.remove(user).status_code, 403)
        self.assertTrue(Review.objects.exists())
        self.assertEqual(self.remove(self.lead).status_code, 200)


class CommissionActionTests(ActionTestBase):

    def mark_paid(self, commission, user=None, data=None):
        return self.post(user or self.commissions_agent, 'support-commission-mark-paid',
                         commission, data)

    def cancel(self, commission, user=None, data=None):
        return self.post(user or self.commissions_agent, 'support-commission-cancel',
                         commission, data)

    def test_pending_commission_can_be_marked_paid(self):
        commission = self.make_commission()
        response = self.mark_paid(commission)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'paid')
        commission.refresh_from_db()
        self.assertIsNotNone(commission.paid_at)
        entry = self.audit()
        self.assertEqual(entry.action, 'commission.mark_paid')
        self.assertEqual(entry.data['before'], {'status': 'pending', 'amount': '25.00'})

    def test_paid_or_cancelled_commission_cannot_be_paid_again(self):
        paid = self.make_commission()
        self.mark_paid(paid)
        original_paid_at = Commission.objects.get(pk=paid.pk).paid_at
        self.assertEqual(self.mark_paid(paid).status_code, 400)
        self.assertEqual(Commission.objects.get(pk=paid.pk).paid_at, original_paid_at)

        cancelled = self.make_commission(Commission.Status.CANCELLED)
        self.assertEqual(self.mark_paid(cancelled).status_code, 400)
        self.assertEqual(SupportAuditLog.objects.count(), 1)       # الأولى بس

    def test_pending_commission_can_be_cancelled(self):
        commission = self.make_commission()
        response = self.cancel(commission)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Commission.objects.get(pk=commission.pk).status, Commission.Status.CANCELLED)
        self.assertEqual(self.audit().action, 'commission.cancel')

    def test_paid_or_cancelled_commission_cannot_be_cancelled(self):
        # العمولة المدفوعة سجل مالي: ما تتلغيش
        paid = self.make_commission(Commission.Status.PAID)
        cancelled = self.make_commission(Commission.Status.CANCELLED)
        for commission in (paid, cancelled):
            with self.subTest(status=commission.status):
                self.assertEqual(self.cancel(commission).status_code, 400)
        self.assertEqual(Commission.objects.get(pk=paid.pk).status, Commission.Status.PAID)
        self.assertFalse(SupportAuditLog.objects.exists())

    def test_reason_and_permission_are_required(self):
        commission = self.make_commission()
        self.assertEqual(self.mark_paid(commission, data={'reason': 'x'}).status_code, 400)
        self.assertEqual(self.cancel(commission, data={}).status_code, 400)
        for user in (self.viewer, self.orders_agent, self.offers_agent, self.reviews_agent,
                     self.customer, self.tech, self.customer_in_group):
            with self.subTest(user=user.username):
                self.assertEqual(self.mark_paid(commission, user).status_code, 403)
                self.assertEqual(self.cancel(commission, user).status_code, 403)
        self.assertEqual(Commission.objects.get(pk=commission.pk).status, Commission.Status.PENDING)
        self.assertEqual(self.mark_paid(commission, self.lead).status_code, 200)


# ═════════════════════════════════════════════
# 5) المحادثات
# ═════════════════════════════════════════════
@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class ChatAccessTests(FixtureMixin, APITestCase):

    def setUp(self):
        self.order = self.make_order(S.ASSIGNED, technician=self.tech)
        self.conversation = Conversation.objects.create(
            order=self.order, customer=self.customer, technician=self.tech)
        self.url = reverse('support-conversation-messages', args=[self.conversation.pk])

    def add_messages(self, count):
        return [
            Message.objects.create(
                conversation=self.conversation,
                sender=self.tech if i % 2 else self.customer,
                content=f'm{i}',
            )
            for i in range(count)
        ]

    def test_support_reads_messages_newest_first(self):
        self.add_messages(3)
        self.client.force_authenticate(self.chat_agent)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([m['content'] for m in response.data['results']], ['m2', 'm1', 'm0'])
        self.assertEqual(response.data['results'][0]['sender']['id'], self.customer.id)

    def test_opening_a_conversation_is_logged(self):
        self.add_messages(1)
        self.client.force_authenticate(self.chat_agent)
        self.client.get(self.url)
        entry = SupportAuditLog.objects.get()
        self.assertEqual(entry.actor_id, self.chat_agent.id)
        self.assertEqual(entry.action, 'chat.view_messages')
        self.assertEqual(entry.object_type, 'conversation')
        self.assertEqual(entry.object_id, self.conversation.pk)

    def test_paging_through_one_conversation_is_logged_once(self):
        self.add_messages(35)
        self.client.force_authenticate(self.chat_agent)
        first = self.client.get(self.url)
        self.assertEqual(len(first.data['results']), 30)
        second = self.client.get(first.data['next'])
        self.assertEqual(len(second.data['results']), 5)
        self.assertEqual(SupportAuditLog.objects.filter(action='chat.view_messages').count(), 1)

    def test_each_new_opening_is_logged_again(self):
        self.client.force_authenticate(self.chat_agent)
        self.client.get(self.url)
        self.client.get(self.url)
        self.assertEqual(SupportAuditLog.objects.count(), 2)

    def test_reading_does_not_mark_messages_as_read(self):
        # لو الدعم علّم "مقروء"، العميل والفني يفتكروا إن الطرف التاني شاف رسالتهم
        self.add_messages(4)
        self.client.force_authenticate(self.lead)
        self.client.get(self.url)
        self.assertFalse(Message.objects.filter(conversation=self.conversation, is_read=True).exists())

    def test_support_cannot_write_into_a_conversation(self):
        self.client.force_authenticate(self.lead)
        response = self.client.post(
            reverse('message-list'),
            {'conversation': self.conversation.pk, 'content': 'من الدعم'}, format='json')
        self.assertEqual(response.status_code, 400)               # مش طرف في المحادثة
        self.assertFalse(Message.objects.exists())

    def test_only_chat_teams_can_open_messages(self):
        self.add_messages(1)
        for user in (self.orders_agent, self.offers_agent, self.reviews_agent,
                     self.commissions_agent, self.no_group, self.customer_in_group):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user)
                self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertFalse(SupportAuditLog.objects.exists())        # الرفض ما اتسجّلش كقراءة
        for user in (self.viewer, self.chat_agent, self.lead, self.admin):
            with self.subTest(allowed=user.username):
                self.client.force_authenticate(user)
                self.assertEqual(self.client.get(self.url).status_code, 200)


# ═════════════════════════════════════════════
# 6) سجل المراجعة
# ═════════════════════════════════════════════
@override_settings(PASSWORD_HASHERS=FAST_HASHER)
class AuditLogTests(FixtureMixin, APITestCase):

    def test_log_entries_cannot_be_modified_or_deleted(self):
        entry = SupportAuditLog.objects.create(
            actor=self.lead, action='order.force_cancel',
            object_type='serviceorder', object_id=1, reason='سبب',
        )
        entry.reason = 'معدّل'
        with self.assertRaises(RuntimeError):
            entry.save()
        with self.assertRaises(RuntimeError):
            entry.delete()
        self.assertEqual(SupportAuditLog.objects.get().reason, 'سبب')

    def test_lead_can_filter_the_log(self):
        order = self.make_order(S.ASSIGNED, technician=self.tech)
        other = self.make_order(S.ASSIGNED, technician=self.tech)
        self.client.force_authenticate(self.orders_agent)
        for target in (order, other):
            self.client.post(
                reverse('support-order-force-cancel', args=[target.pk]), REASON, format='json')

        self.client.force_authenticate(self.lead)
        url = reverse('support-audit-list')
        everything = self.client.get(url)
        self.assertEqual(len(everything.data['results']), 2)
        one = self.client.get(url, {'object_type': 'serviceorder', 'object_id': order.pk})
        self.assertEqual(len(one.data['results']), 1)
        self.assertEqual(one.data['results'][0]['actor']['id'], self.orders_agent.id)
        mine = self.client.get(url, {'actor': self.orders_agent.pk})
        self.assertEqual(len(mine.data['results']), 2)
        none = self.client.get(url, {'actor': self.lead.pk})
        self.assertEqual(none.data['results'], [])

    def test_agents_cannot_read_the_log(self):
        for user in (self.viewer, self.orders_agent, self.chat_agent, self.commissions_agent):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user)
                self.assertEqual(self.client.get(reverse('support-audit-list')).status_code, 403)

    def test_actor_with_logs_cannot_be_deleted(self):
        SupportAuditLog.objects.create(
            actor=self.lead, action='order.force_cancel',
            object_type='serviceorder', object_id=1)
        from django.db.models import ProtectedError
        with self.assertRaises(ProtectedError):
            User.objects.get(pk=self.lead.pk).delete()


# ═════════════════════════════════════════════
# 7) العزل عن الـ endpoints القديمة
# ═════════════════════════════════════════════
@override_settings(PASSWORD_HASHERS=FAST_HASHER, CACHES=LOCMEM)
class IsolationTests(FixtureMixin, APITestCase):

    def setUp(self):
        cache.clear()
        order = self.make_order(S.COMPLETED, technician=self.tech, final_price=Decimal('250.00'))
        self.make_offer(order, self.tech, accepted=True)
        Commission.objects.create(order=order, technician=self.tech, amount=Decimal('25.00'))
        Review.objects.create(order=order, customer=self.customer, technician=self.tech, stars=5)
        self.conversation = Conversation.objects.create(
            order=order, customer=self.customer, technician=self.tech)
        Message.objects.create(conversation=self.conversation, sender=self.customer, content='x')
        self.open_order = self.make_order(S.OPEN)

    def test_support_sees_nothing_through_the_regular_endpoints(self):
        # محتاج التعديل في orders/api.py: get_queryset ما يرجّعش base.all() لأي دور غير الأدمن
        for user in (self.lead, self.viewer, self.no_group):
            self.client.force_authenticate(user)
            for url_name in ('order-list', 'offer-list', 'commission-list',
                             'review-list', 'conversation-list', 'message-list'):
                with self.subTest(user=user.username, endpoint=url_name):
                    response = self.client.get(reverse(url_name))
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data['results'], [])

    def test_support_cannot_use_customer_or_admin_actions_on_the_regular_endpoints(self):
        self.client.force_authenticate(self.lead)
        cancel = self.client.post(reverse('order-cancel', args=[self.open_order.pk]))
        self.assertEqual(cancel.status_code, 403)
        commission = Commission.objects.get()
        pay = self.client.post(reverse('commission-mark-paid', args=[commission.pk]))
        self.assertEqual(pay.status_code, 403)               # لازم عبر /api/support/ (مسجّل)
        self.assertEqual(Commission.objects.get().status, Commission.Status.PENDING)

    def test_nobody_can_register_as_support(self):
        # محتاج RegisterSerializer.validate_role يقبل customer و technician بس
        with mock.patch('accounts.services._send_sms', return_value=True):
            response = self.client.post('/api/auth/register/', {
                'username': 'wannabe', 'password': 'Str0ng!Pass99',
                'phone': '01012345678', 'role': 'support',
            }, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username='wannabe').exists())

    def test_support_users_never_keep_admin_flags(self):
        sneaky = User.objects.create_user(
            username='sp_sneaky', password='Pass12345!', phone='+201000001399',
            role=User.Role.SUPPORT, is_staff=True, is_superuser=True,
        )
        sneaky.refresh_from_db()
        self.assertFalse(sneaky.is_staff)
        self.assertFalse(sneaky.is_superuser)

        promoted = User.objects.get(pk=self.customer2.pk)         # عميل اتحوّل لدعم
        promoted.role = User.Role.SUPPORT
        promoted.is_staff = True
        promoted.save()
        promoted.refresh_from_db()
        self.assertFalse(promoted.is_staff)

    def test_real_admins_keep_their_flags(self):
        admin = User.objects.create_user(
            username='sp_real_admin', password='Pass12345!', phone='+201000001398',
            role=User.Role.ADMIN, is_staff=True,
        )
        admin.refresh_from_db()
        self.assertTrue(admin.is_staff)

    def test_support_login_works_like_everyone_else(self):
        response = self.client.post(
            '/api/auth/login/', {'username': 'sp_lead', 'password': 'Pass12345!'}, format='json')
        self.assertEqual(response.status_code, 200)
        access = response.data['access']
        self.client.credentials(HTTP_AUTHORIZATION=f'Bearer {access}')
        self.assertEqual(self.client.get(reverse('support-order-list')).status_code, 200)
