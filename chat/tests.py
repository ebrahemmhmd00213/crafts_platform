"""
اختبارات الشات.

أهم حاجة هنا الخصوصية: محادثة العميل مع الفني ما تتقراش ولا يتبعت فيها من أي حد تاني.
وبعدها قواعد الإغلاق (فترة السماح بعد الإنهاء)، وإن الرسائل أثر ما بيتغيّرش.

  1) قواعد فتح وإغلاق المحادثة (chat.services)
  2) إرسال الرسائل: الصلاحيات، والتحقق، والإغلاق، والإشعار، وحد المعدل
  3) قراءة الرسائل: الخصوصية، وعدم التعديل والحذف، والترقيم بـ cursor
  4) المحادثات: القائمة، وغير المقروء، وتعليم المقروء، وعدد الـ queries
  5) تكامل مع الطلبات: الانسحاب والإلغاء

التشغيل:
    python manage.py test chat
    python manage.py test chat --keepdb --buffer
"""
from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import ServiceType, TechnicianProfile, User
from orders.models import ServiceOrder

from .models import Conversation, Message
from .services import chat_closes_at, chat_is_open, grace_period

_UNSET = object()

# الـ throttle بيعتمد على الكاش: نستخدم كاش في الذاكرة عشان الاختبارات ما تلمسش Redis
LOCMEM = {
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'chat-tests',
    }
}


# ═════════════════════════════════════════════
# أدوات مشتركة
# ═════════════════════════════════════════════
class FixtureMixin:
    """مستخدمون وطلبات ومحادثات ورسائل جاهزة."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.service_type, _ = ServiceType.objects.get_or_create(
            slug='test-chat-service',
            defaults={'name': 'test chat service'},
        )
        cls.customer = cls._user('ch_customer1', '+201000000201', User.Role.CUSTOMER)
        cls.customer2 = cls._user('ch_customer2', '+201000000202', User.Role.CUSTOMER)
        cls.tech_a = cls._user('ch_tech_a', '+201000000203', User.Role.TECHNICIAN)
        cls.tech_b = cls._user('ch_tech_b', '+201000000204', User.Role.TECHNICIAN)

    @staticmethod
    def _user(username, phone, role):
        return User.objects.create_user(
            username=username,
            password='Pass12345!',
            phone=phone,
            role=role,
            is_phone_verified=True,
        )

    def make_order(self, status=ServiceOrder.Status.ASSIGNED, customer=None,
                   technician=_UNSET, completed_ago=None):
        """completed_ago: منذ كم أُنهي الطلب (timedelta). None = ما اتنهاش."""
        if technician is _UNSET:
            technician = self.tech_a
        return ServiceOrder.objects.create(
            customer=customer or self.customer,
            technician=technician,
            title='order',
            service_type=self.service_type,
            final_price=100,
            status=status,
            completed_at=None if completed_ago is None else timezone.now() - completed_ago,
        )

    def make_conversation(self, order=None):
        order = order or self.make_order()
        return Conversation.objects.create(
            order=order,
            customer=order.customer,
            technician=order.technician,
        )

    @staticmethod
    def make_message(conversation, sender, content='مرحبا', is_read=False):
        return Message.objects.create(
            conversation=conversation, sender=sender, content=content, is_read=is_read,
        )


# ═════════════════════════════════════════════
# 1) قواعد فتح وإغلاق المحادثة
# ═════════════════════════════════════════════
class ChatOpenRulesTests(FixtureMixin, TestCase):

    def check(self, order):
        return chat_is_open(order, self.make_conversation(order))

    def test_open_while_order_is_assigned_or_in_progress(self):
        for status in (ServiceOrder.Status.ASSIGNED, ServiceOrder.Status.IN_PROGRESS):
            with self.subTest(status=status):
                order = self.make_order(status)
                conversation = self.make_conversation(order)
                self.assertTrue(chat_is_open(order, conversation))
                self.assertIsNone(chat_closes_at(order, conversation))   # من غير موعد انتهاء

    def test_closed_when_order_is_cancelled(self):
        order = self.make_order(ServiceOrder.Status.CANCELLED)
        self.assertFalse(self.check(order))

    def test_closed_when_order_is_not_assigned_yet(self):
        for status in (ServiceOrder.Status.OPEN, ServiceOrder.Status.OFFERS_RECEIVED):
            with self.subTest(status=status):
                self.assertFalse(self.check(self.make_order(status)))

    def test_open_after_completion_inside_grace_period(self):
        order = self.make_order(
            ServiceOrder.Status.COMPLETED,
            completed_ago=grace_period() - timedelta(minutes=1),
        )
        conversation = self.make_conversation(order)
        self.assertTrue(chat_is_open(order, conversation))
        self.assertEqual(chat_closes_at(order, conversation),
                         order.completed_at + grace_period())

    def test_closed_after_grace_period(self):
        order = self.make_order(
            ServiceOrder.Status.COMPLETED,
            completed_ago=grace_period() + timedelta(minutes=1),
        )
        self.assertFalse(self.check(order))

    def test_reviewed_order_follows_the_same_grace_period(self):
        # التقييم ما يقفلش المحادثة، والمدة بتتحسب من وقت الإنهاء مش من وقت التقييم
        inside = self.make_order(
            ServiceOrder.Status.REVIEWED,
            completed_ago=grace_period() - timedelta(minutes=1),
        )
        outside = self.make_order(
            ServiceOrder.Status.REVIEWED,
            completed_ago=grace_period() + timedelta(minutes=1),
        )
        self.assertTrue(self.check(inside))
        self.assertFalse(self.check(outside))

    def test_finished_order_without_completion_time_is_closed(self):
        order = self.make_order(ServiceOrder.Status.COMPLETED, completed_ago=None)
        self.assertFalse(self.check(order))

    def test_closed_when_technician_was_replaced_or_withdrew(self):
        order = self.make_order()
        conversation = self.make_conversation(order)

        order.technician = self.tech_b            # فني تاني اتعيّن
        self.assertFalse(chat_is_open(order, conversation))
        order.technician = None                   # الفني انسحب
        self.assertFalse(chat_is_open(order, conversation))

    @override_settings(CHAT_GRACE_PERIOD_HOURS=1)
    def test_grace_period_is_read_from_settings(self):
        self.assertEqual(grace_period(), timedelta(hours=1))
        old = self.make_order(ServiceOrder.Status.COMPLETED, completed_ago=timedelta(hours=2))
        recent = self.make_order(ServiceOrder.Status.COMPLETED, completed_ago=timedelta(minutes=30))
        self.assertFalse(self.check(old))
        self.assertTrue(self.check(recent))


# ═════════════════════════════════════════════
# 2) إرسال الرسائل
# ═════════════════════════════════════════════
@override_settings(CACHES=LOCMEM)
class SendMessageTests(FixtureMixin, APITestCase):

    def setUp(self):
        cache.clear()
        self.order = self.make_order()
        self.conversation = self.make_conversation(self.order)
        self.list_url = reverse('message-list')

    def send(self, user, content='مرحبا', conversation=None, **extra):
        self.client.force_authenticate(user)
        payload = {'conversation': (conversation or self.conversation).pk, 'content': content}
        payload.update(extra)
        return self.client.post(self.list_url, payload, format='json')

    def set_order(self, **fields):
        ServiceOrder.objects.filter(pk=self.order.pk).update(**fields)

    def message_count(self):
        return Message.objects.filter(conversation=self.conversation).count()

    # ── مين يقدر يبعت ───────────────────────────
    def test_customer_can_send(self):
        response = self.send(self.customer)
        self.assertEqual(response.status_code, 201, response.data)
        message = Message.objects.get(conversation=self.conversation)
        self.assertEqual(message.sender_id, self.customer.id)

    def test_technician_can_send(self):
        response = self.send(self.tech_a)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Message.objects.get().sender_id, self.tech_a.id)

    def test_outsider_customer_cannot_send_into_someone_elses_conversation(self):
        self.assertEqual(self.send(self.customer2).status_code, 400)
        self.assertEqual(self.message_count(), 0)

    def test_outsider_technician_cannot_send_into_someone_elses_conversation(self):
        self.assertEqual(self.send(self.tech_b).status_code, 400)
        self.assertEqual(self.message_count(), 0)

    def test_anonymous_gets_401(self):
        self.client.force_authenticate(None)
        response = self.client.post(
            self.list_url,
            {'conversation': self.conversation.pk, 'content': 'x'},
            format='json',
        )
        self.assertEqual(response.status_code, 401)

    def test_sender_comes_from_the_logged_in_user_not_the_request(self):
        response = self.send(self.customer, sender=self.tech_a.pk)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(Message.objects.get().sender_id, self.customer.id)

    def test_client_cannot_mark_own_message_as_read(self):
        self.send(self.customer, is_read=True)
        self.assertFalse(Message.objects.get().is_read)

    # ── التحقق من المحتوى ───────────────────────
    def test_empty_or_blank_content_is_rejected(self):
        for content in ('', '   '):
            with self.subTest(content=repr(content)):
                self.assertEqual(self.send(self.customer, content).status_code, 400)
        self.assertEqual(self.message_count(), 0)

    def test_content_length_limit(self):
        self.assertEqual(self.send(self.customer, 'x' * 2000).status_code, 201)
        self.assertEqual(self.send(self.customer, 'x' * 2001).status_code, 400)
        self.assertEqual(self.message_count(), 1)

    def test_conversation_is_required(self):
        self.client.force_authenticate(self.customer)
        response = self.client.post(self.list_url, {'content': 'x'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_sending_bumps_the_conversation_updated_at(self):
        before = self.conversation.updated_at
        self.send(self.customer)
        self.conversation.refresh_from_db()
        self.assertGreater(self.conversation.updated_at, before)

    # ── الإغلاق ─────────────────────────────────
    def test_cannot_send_after_order_is_cancelled(self):
        self.set_order(status=ServiceOrder.Status.CANCELLED, technician=None)
        self.assertEqual(self.send(self.customer).status_code, 400)
        self.assertEqual(self.send(self.tech_a).status_code, 400)
        self.assertEqual(self.message_count(), 0)

    def test_cannot_send_after_technician_withdrew(self):
        self.set_order(status=ServiceOrder.Status.OFFERS_RECEIVED, technician=None)
        self.assertEqual(self.send(self.customer).status_code, 400)
        self.assertEqual(self.message_count(), 0)

    def test_old_technician_cannot_send_after_being_replaced(self):
        self.set_order(technician=self.tech_b)
        self.assertEqual(self.send(self.tech_a).status_code, 400)
        self.assertEqual(self.send(self.customer).status_code, 400)
        self.assertEqual(self.message_count(), 0)

    def test_can_send_after_completion_inside_grace_period(self):
        self.set_order(
            status=ServiceOrder.Status.COMPLETED,
            completed_at=timezone.now() - grace_period() + timedelta(minutes=1),
        )
        self.assertEqual(self.send(self.customer).status_code, 201)

    def test_can_send_after_review_inside_grace_period(self):
        self.set_order(
            status=ServiceOrder.Status.REVIEWED,
            completed_at=timezone.now() - grace_period() + timedelta(minutes=1),
        )
        self.assertEqual(self.send(self.tech_a).status_code, 201)

    def test_cannot_send_after_grace_period(self):
        self.set_order(
            status=ServiceOrder.Status.COMPLETED,
            completed_at=timezone.now() - grace_period() - timedelta(minutes=1),
        )
        self.assertEqual(self.send(self.customer).status_code, 400)
        self.assertEqual(self.message_count(), 0)

    # ── الإشعار ─────────────────────────────────
    @mock.patch('chat.notifications._send')
    def test_other_party_is_notified_after_commit(self, mock_send):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.send(self.customer)
        self.assertEqual(response.status_code, 201, response.data)

        mock_send.assert_called_once()
        args, kwargs = mock_send.call_args
        self.assertEqual(args[0].pk, self.tech_a.pk)             # المستلم هو الفني
        self.assertEqual(kwargs['data']['type'], 'new_message')
        self.assertEqual(kwargs['data']['conversation_id'], str(self.conversation.id))

    @mock.patch('chat.notifications._send')
    def test_customer_is_notified_when_technician_sends(self, mock_send):
        with self.captureOnCommitCallbacks(execute=True):
            self.send(self.tech_a)
        args, _ = mock_send.call_args
        self.assertEqual(args[0].pk, self.customer.pk)

    @mock.patch('chat.notifications._send')
    def test_no_notification_when_message_is_rejected(self, mock_send):
        self.set_order(status=ServiceOrder.Status.CANCELLED, technician=None)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.send(self.customer).status_code, 400)
        mock_send.assert_not_called()

    def test_notification_failure_does_not_break_sending(self):
        with mock.patch('chat.notifications._send', side_effect=RuntimeError('fcm down')):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.send(self.customer)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self.message_count(), 1)

    # ── حد المعدل ───────────────────────────────
    def test_sending_is_rate_limited_per_user(self):
        rate = settings.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES']['chat_send']
        limit = int(rate.split('/')[0])

        for i in range(limit):
            self.assertEqual(self.send(self.customer, f'm{i}').status_code, 201)
        self.assertEqual(self.send(self.customer, 'one more').status_code, 429)
        self.assertEqual(self.message_count(), limit)

        # الحد لكل مستخدم: الفني ما اتأثرش
        self.assertEqual(self.send(self.tech_a, 'hi').status_code, 201)


# ═════════════════════════════════════════════
# 3) قراءة الرسائل
# ═════════════════════════════════════════════
@override_settings(CACHES=LOCMEM)
class ReadMessageTests(FixtureMixin, APITestCase):

    def setUp(self):
        cache.clear()
        self.order = self.make_order()
        self.conversation = self.make_conversation(self.order)
        self.other_order = self.make_order(customer=self.customer2, technician=self.tech_b)
        self.other_conversation = self.make_conversation(self.other_order)
        self.list_url = reverse('message-list')

    def detail_url(self, message):
        return reverse('message-detail', args=[message.pk])

    @staticmethod
    def result_ids(response):
        return {item['id'] for item in response.data['results']}

    # ── الخصوصية ────────────────────────────────
    def test_list_returns_only_messages_of_my_conversations(self):
        mine = self.make_message(self.conversation, self.customer, 'mine')
        theirs = self.make_message(self.other_conversation, self.customer2, 'theirs')

        self.client.force_authenticate(self.customer)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {mine.id})
        self.client.force_authenticate(self.tech_a)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {mine.id})
        self.client.force_authenticate(self.customer2)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {theirs.id})

    def test_outsider_sees_nothing(self):
        self.make_message(self.conversation, self.customer)
        outsider = self._user('ch_outsider', '+201000000205', User.Role.CUSTOMER)
        self.client.force_authenticate(outsider)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.result_ids(response), set())

    def test_conversation_filter_returns_only_that_conversation(self):
        mine = self.make_message(self.conversation, self.customer)
        self.make_message(self.other_conversation, self.customer2)
        self.client.force_authenticate(self.customer)
        response = self.client.get(self.list_url, {'conversation': self.conversation.pk})
        self.assertEqual(self.result_ids(response), {mine.id})

    def test_conversation_filter_cannot_expose_someone_elses_conversation(self):
        self.make_message(self.other_conversation, self.customer2)
        self.client.force_authenticate(self.customer)
        response = self.client.get(self.list_url, {'conversation': self.other_conversation.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.result_ids(response), set())

    def test_non_numeric_conversation_filter_does_not_crash(self):
        self.client.force_authenticate(self.customer)
        response = self.client.get(self.list_url, {'conversation': 'abc'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.result_ids(response), set())

    def test_retrieve_allowed_for_participants_only(self):
        message = self.make_message(self.conversation, self.customer)
        for user in (self.customer, self.tech_a):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user)
                self.assertEqual(self.client.get(self.detail_url(message)).status_code, 200)
        for user in (self.customer2, self.tech_b):
            with self.subTest(user=user.username):
                self.client.force_authenticate(user)
                self.assertEqual(self.client.get(self.detail_url(message)).status_code, 404)

    # ── الرسائل أثر: مفيش تعديل ولا حذف ─────────
    def test_messages_cannot_be_edited_or_deleted(self):
        message = self.make_message(self.conversation, self.customer, 'الأصل')
        self.client.force_authenticate(self.customer)           # حتى صاحب الرسالة
        url = self.detail_url(message)

        self.assertEqual(self.client.patch(url, {'content': 'معدّل'}, format='json').status_code, 405)
        self.assertEqual(self.client.put(url, {'content': 'معدّل'}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(url).status_code, 405)

        message.refresh_from_db()
        self.assertEqual(message.content, 'الأصل')

    # ── الترتيب والترقيم ────────────────────────
    def test_newest_messages_come_first(self):
        for i in range(3):
            self.make_message(self.conversation, self.customer, f'm{i}')
        self.client.force_authenticate(self.customer)
        response = self.client.get(self.list_url, {'conversation': self.conversation.pk})
        self.assertEqual([m['content'] for m in response.data['results']], ['m2', 'm1', 'm0'])

    def test_cursor_pagination_walks_all_messages_without_duplicates(self):
        for i in range(35):
            self.make_message(self.conversation, self.customer, f'm{i}')
        self.client.force_authenticate(self.customer)

        first = self.client.get(self.list_url, {'conversation': self.conversation.pk})
        self.assertEqual(len(first.data['results']), 30)
        self.assertEqual(first.data['results'][0]['content'], 'm34')
        self.assertIsNotNone(first.data['next'])

        second = self.client.get(first.data['next'])
        self.assertEqual(len(second.data['results']), 5)
        self.assertIsNone(second.data['next'])

        ids = [m['id'] for m in first.data['results'] + second.data['results']]
        self.assertEqual(len(ids), len(set(ids)))

    def test_new_message_while_paging_does_not_shift_or_duplicate_pages(self):
        for i in range(35):
            self.make_message(self.conversation, self.customer, f'm{i}')
        self.client.force_authenticate(self.customer)

        first = self.client.get(self.list_url, {'conversation': self.conversation.pk})
        self.make_message(self.conversation, self.tech_a, 'وصلت وإنت بتقلّب')
        second = self.client.get(first.data['next'])

        ids = [m['id'] for m in first.data['results'] + second.data['results']]
        self.assertEqual(len(ids), 35)                  # الرسالة الجديدة ما دخلتش في النص
        self.assertEqual(len(ids), len(set(ids)))       # ولا حاجة اتكررت


# ═════════════════════════════════════════════
# 4) المحادثات
# ═════════════════════════════════════════════
@override_settings(CACHES=LOCMEM)
class ConversationAPITests(FixtureMixin, APITestCase):

    def setUp(self):
        cache.clear()
        self.order = self.make_order()
        self.conversation = self.make_conversation(self.order)
        self.other_order = self.make_order(customer=self.customer2, technician=self.tech_b)
        self.other_conversation = self.make_conversation(self.other_order)
        self.list_url = reverse('conversation-list')

    def detail_url(self, conversation):
        return reverse('conversation-detail', args=[conversation.pk])

    def messages_url(self, conversation):
        return reverse('conversation-messages', args=[conversation.pk])

    def conversation_data(self, user, conversation=None):
        conversation = conversation or self.conversation
        self.client.force_authenticate(user)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        return next(c for c in response.data['results'] if c['id'] == conversation.id)

    # ── الخصوصية ────────────────────────────────
    def test_each_user_sees_only_own_conversations(self):
        expectations = {
            self.customer: {self.conversation.id},
            self.tech_a: {self.conversation.id},
            self.customer2: {self.other_conversation.id},
            self.tech_b: {self.other_conversation.id},
        }
        for user, expected in expectations.items():
            with self.subTest(user=user.username):
                self.client.force_authenticate(user)
                response = self.client.get(self.list_url)
                self.assertEqual({c['id'] for c in response.data['results']}, expected)

    def test_cannot_open_someone_elses_conversation(self):
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.get(self.detail_url(self.other_conversation)).status_code, 404)
        self.assertEqual(self.client.get(self.messages_url(self.other_conversation)).status_code, 404)

    def test_conversations_are_read_only(self):
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.post(self.list_url, {}, format='json').status_code, 405)
        self.assertEqual(self.client.delete(self.detail_url(self.conversation)).status_code, 405)

    # ── آخر رسالة وغير المقروء ──────────────────
    def test_last_message_and_unread_count(self):
        self.make_message(self.conversation, self.tech_a, 'الأولى')
        self.make_message(self.conversation, self.tech_a, 'التانية')
        self.make_message(self.conversation, self.tech_a, 'الثالثة')
        self.make_message(self.conversation, self.customer, 'ردّي')

        customer_view = self.conversation_data(self.customer)
        self.assertEqual(customer_view['last_message']['content'], 'ردّي')
        self.assertEqual(customer_view['unread_count'], 3)       # رسايل الفني بس

        tech_view = self.conversation_data(self.tech_a)
        self.assertEqual(tech_view['unread_count'], 1)           # رسالة العميل بس

    def test_conversation_without_messages(self):
        data = self.conversation_data(self.customer)
        self.assertIsNone(data['last_message'])
        self.assertEqual(data['unread_count'], 0)

    def test_read_messages_are_not_counted(self):
        self.make_message(self.conversation, self.tech_a, 'قديمة', is_read=True)
        self.make_message(self.conversation, self.tech_a, 'جديدة')
        self.assertEqual(self.conversation_data(self.customer)['unread_count'], 1)

    # ── is_open و closes_at ─────────────────────
    def test_is_open_and_closes_at_for_active_order(self):
        data = self.conversation_data(self.customer)
        self.assertTrue(data['is_open'])
        self.assertIsNone(data['closes_at'])

    def test_is_open_and_closes_at_after_completion(self):
        ServiceOrder.objects.filter(pk=self.order.pk).update(
            status=ServiceOrder.Status.COMPLETED,
            completed_at=timezone.now() - timedelta(hours=1),
        )
        data = self.conversation_data(self.customer)
        self.assertTrue(data['is_open'])
        self.assertIsNotNone(data['closes_at'])

    def test_is_open_false_after_grace_period_and_after_cancel(self):
        ServiceOrder.objects.filter(pk=self.order.pk).update(
            status=ServiceOrder.Status.COMPLETED,
            completed_at=timezone.now() - grace_period() - timedelta(minutes=1),
        )
        self.assertFalse(self.conversation_data(self.customer)['is_open'])

        ServiceOrder.objects.filter(pk=self.order.pk).update(
            status=ServiceOrder.Status.CANCELLED, technician=None,
        )
        data = self.conversation_data(self.customer)
        self.assertFalse(data['is_open'])
        self.assertIsNone(data['closes_at'])

    # ── رسائل المحادثة وتعليم المقروء ───────────
    def test_opening_messages_marks_only_the_other_partys_messages_as_read(self):
        theirs = self.make_message(self.conversation, self.tech_a, 'من الفني')
        mine = self.make_message(self.conversation, self.customer, 'مني')

        self.client.force_authenticate(self.customer)
        response = self.client.get(self.messages_url(self.conversation))
        self.assertEqual(response.status_code, 200)

        theirs.refresh_from_db()
        mine.refresh_from_db()
        self.assertTrue(theirs.is_read)
        self.assertFalse(mine.is_read)          # رسالتي أنا ما اتعلّمتش مقروءة
        self.assertEqual(self.conversation_data(self.customer)['unread_count'], 0)

    def test_only_the_returned_page_is_marked_as_read(self):
        for i in range(5):
            self.make_message(self.conversation, self.tech_a, f'm{i}')

        self.client.force_authenticate(self.customer)
        response = self.client.get(self.messages_url(self.conversation), {'page_size': 2})
        results = response.data['results']

        self.assertEqual([m['content'] for m in results], ['m4', 'm3'])    # الأحدث أولاً
        self.assertTrue(all(m['is_read'] for m in results))
        unread = Message.objects.filter(
            conversation=self.conversation, sender=self.tech_a, is_read=False
        ).count()
        self.assertEqual(unread, 3)             # اللي ما ظهرش لسه غير مقروء

    def test_outsider_opening_messages_marks_nothing_as_read(self):
        message = self.make_message(self.conversation, self.tech_a)
        self.client.force_authenticate(self.customer2)
        self.assertEqual(self.client.get(self.messages_url(self.conversation)).status_code, 404)
        message.refresh_from_db()
        self.assertFalse(message.is_read)

    # ── الأداء ──────────────────────────────────
    def test_number_of_queries_does_not_grow_with_conversations(self):
        self.make_message(self.conversation, self.tech_a, 'x')
        self.client.force_authenticate(self.customer)

        def count_queries():
            with CaptureQueriesContext(connection) as context:
                response = self.client.get(self.list_url)
            self.assertEqual(response.status_code, 200)
            return len(context)

        baseline = count_queries()
        for _ in range(5):
            conversation = self.make_conversation(self.make_order())
            self.make_message(conversation, self.tech_a, 'x')
            self.make_message(conversation, self.customer, 'y')

        # لو الرقم زاد يبقى فيه N+1 رجع (query لكل محادثة)
        self.assertEqual(count_queries(), baseline)


# ═════════════════════════════════════════════
# 5) تكامل مع الطلبات: الانسحاب والإلغاء
# ═════════════════════════════════════════════
@override_settings(CACHES=LOCMEM)
class ChatLifecycleTests(FixtureMixin, APITestCase):

    def setUp(self):
        cache.clear()
        TechnicianProfile.objects.create(
            user=self.tech_a,
            service_type=self.service_type,
            id_document='ids/test.jpg',
            photo='photos/test.jpg',
            status=TechnicianProfile.Status.APPROVED,
        )
        self.order = self.make_order()
        self.conversation = self.make_conversation(self.order)
        self.make_message(self.conversation, self.customer, 'ابدأ إمتى؟')
        self.make_message(self.conversation, self.tech_a, 'بكرة الصبح')

    def test_withdrawn_technician_loses_access_to_the_conversation(self):
        self.client.force_authenticate(self.tech_a)
        response = self.client.post(reverse('order-withdraw', args=[self.order.pk]))
        self.assertEqual(response.status_code, 200, response.data)

        self.assertFalse(Conversation.objects.filter(order=self.order).exists())
        self.assertEqual(
            self.client.get(reverse('conversation-detail', args=[self.conversation.pk])).status_code,
            404,
        )
        messages = self.client.get(reverse('message-list'))
        self.assertEqual(messages.data['results'], [])

    def test_new_technician_does_not_see_the_old_technicians_messages(self):
        self.client.force_authenticate(self.tech_a)
        self.client.post(reverse('order-withdraw', args=[self.order.pk]))

        # زي ما accept بيعمل: محادثة جديدة للفني الجديد
        ServiceOrder.objects.filter(pk=self.order.pk).update(
            technician=self.tech_b, status=ServiceOrder.Status.ASSIGNED,
        )
        order = ServiceOrder.objects.get(pk=self.order.pk)
        Conversation.objects.get_or_create(
            order=order, defaults={'customer': order.customer, 'technician': self.tech_b},
        )

        self.client.force_authenticate(self.tech_b)
        response = self.client.get(reverse('message-list'))
        self.assertEqual(response.data['results'], [])

    def test_cancelling_closes_the_chat_but_history_stays_readable(self):
        self.client.force_authenticate(self.customer)
        response = self.client.post(reverse('order-cancel', args=[self.order.pk]))
        self.assertEqual(response.status_code, 200, response.data)

        sent = self.client.post(
            reverse('message-list'),
            {'conversation': self.conversation.pk, 'content': 'لسه هنا؟'},
            format='json',
        )
        self.assertEqual(sent.status_code, 400)

        history = self.client.get(
            reverse('message-list'), {'conversation': self.conversation.pk}
        )
        self.assertEqual(history.status_code, 200)
        self.assertEqual(len(history.data['results']), 2)       # الأثر محفوظ
