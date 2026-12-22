"""
اختبارات التقييمات.

المتوسط (avg_rating) بيأثر على ترتيب الفنيين في find_nearby_technicians،
فأي خطأ فيه صامت (من غير رسالة خطأ). الاختبارات دي بتغطي:
  - حساب المتوسط عند الإنشاء والتعديل والحذف
  - تحوّل الطلب بين completed و reviewed
  - قيود قاعدة البيانات
  - مين يقدر يقيّم ويعدّل ويحذف ويشوف
  - مهلة التعديل (48 ساعة)
  - الذرّية: لو أي خطوة فشلت، التقييم كله يتلغي

التشغيل:
    python manage.py test reviews
    python manage.py test reviews --keepdb --buffer
"""
from datetime import timedelta
from unittest import mock

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import ServiceType, TechnicianProfile, User
from orders.models import ServiceOrder

from .api import EDIT_WINDOW
from .models import Review

_UNSET = object()


# ═════════════════════════════════════════════
# أدوات مشتركة
# ═════════════════════════════════════════════
class FixtureMixin:
    """مستخدمون وطلبات وتقييمات جاهزة."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # slug مميز: القاعدة (مع --keepdb) ممكن يكون فيها أنواع خدمات مزروعة
        cls.service_type, _ = ServiceType.objects.get_or_create(
            slug='test-reviews-service',
            defaults={'name': 'test reviews service'},
        )
        cls.customer = cls._user('rv_customer1', '+201000000101', User.Role.CUSTOMER)
        cls.customer2 = cls._user('rv_customer2', '+201000000102', User.Role.CUSTOMER)
        cls.tech_a = cls._user('rv_tech_a', '+201000000103', User.Role.TECHNICIAN)
        cls.tech_b = cls._user('rv_tech_b', '+201000000104', User.Role.TECHNICIAN)
        cls.admin = cls._user('rv_admin', '+201000000105', User.Role.ADMIN)
        for tech in (cls.tech_a, cls.tech_b):
            TechnicianProfile.objects.create(
                user=tech,
                service_type=cls.service_type,
                id_document='ids/test.jpg',
                photo='photos/test.jpg',
                status=TechnicianProfile.Status.APPROVED,
            )

    @staticmethod
    def _user(username, phone, role, verified=True):
        return User.objects.create_user(
            username=username,
            password='Pass12345!',
            phone=phone,
            role=role,
            is_phone_verified=verified,
        )

    def make_order(self, customer=None, technician=_UNSET,
                   status=ServiceOrder.Status.COMPLETED):
        if technician is _UNSET:
            technician = self.tech_a
        return ServiceOrder.objects.create(
            customer=customer or self.customer,
            technician=technician,
            title='order',
            service_type=self.service_type,
            final_price=100,
            status=status,
        )

    def make_review(self, order=None, stars=5, comment=''):
        """تقييم مباشر في القاعدة (الـ signals بتشتغل زي الإنتاج)."""
        order = order or self.make_order()
        return Review.objects.create(
            order=order,
            customer=order.customer,
            technician=order.technician,
            stars=stars,
            comment=comment,
        )

    @staticmethod
    def rating_of(technician):
        return TechnicianProfile.objects.get(user=technician).avg_rating


# ═════════════════════════════════════════════
# 1) المتوسط والـ signals
# ═════════════════════════════════════════════
class RatingSignalTests(FixtureMixin, TestCase):

    def test_first_review_sets_the_average(self):
        self.make_review(stars=4)
        self.assertEqual(self.rating_of(self.tech_a), 4.0)

    def test_average_of_several_reviews_is_rounded_to_two_decimals(self):
        for stars in (5, 4, 4):                 # 13 ÷ 3 = 4.333...
            self.make_review(stars=stars)
        self.assertAlmostEqual(self.rating_of(self.tech_a), 4.33, places=2)

    def test_average_is_calculated_per_technician(self):
        self.make_review(self.make_order(technician=self.tech_a), stars=5)
        self.make_review(self.make_order(technician=self.tech_b), stars=2)
        self.assertEqual(self.rating_of(self.tech_a), 5.0)
        self.assertEqual(self.rating_of(self.tech_b), 2.0)

    def test_editing_stars_updates_the_average(self):
        review = self.make_review(stars=5)
        review.stars = 3
        review.save()
        self.assertEqual(self.rating_of(self.tech_a), 3.0)

    def test_deleting_a_review_recalculates_the_average(self):
        high = self.make_review(stars=5)
        self.make_review(stars=3)
        self.assertEqual(self.rating_of(self.tech_a), 4.0)
        high.delete()
        self.assertEqual(self.rating_of(self.tech_a), 3.0)

    def test_deleting_the_last_review_resets_average_to_zero(self):
        review = self.make_review(stars=5)
        review.delete()
        self.assertEqual(self.rating_of(self.tech_a), 0)

    def test_new_review_marks_order_as_reviewed(self):
        order = self.make_order()
        self.make_review(order)
        order.refresh_from_db()
        self.assertEqual(order.status, ServiceOrder.Status.REVIEWED)

    def test_deleting_review_returns_order_to_completed(self):
        order = self.make_order()
        review = self.make_review(order)
        review.delete()
        order.refresh_from_db()
        self.assertEqual(order.status, ServiceOrder.Status.COMPLETED)

    def test_updated_at_is_refreshed_on_order_and_profile(self):
        order = self.make_order()
        profile = TechnicianProfile.objects.get(user=self.tech_a)
        order_before, profile_before = order.updated_at, profile.updated_at

        self.make_review(order)

        order.refresh_from_db()
        profile.refresh_from_db()
        self.assertGreater(order.updated_at, order_before)
        self.assertGreater(profile.updated_at, profile_before)

    def test_technician_without_profile_does_not_crash(self):
        tech_c = self._user('rv_tech_c', '+201000000106', User.Role.TECHNICIAN)
        order = self.make_order(technician=tech_c)
        self.make_review(order)                      # لازم ما يرميش خطأ
        order.refresh_from_db()
        self.assertEqual(order.status, ServiceOrder.Status.REVIEWED)


# ═════════════════════════════════════════════
# 2) قيود قاعدة البيانات
# ═════════════════════════════════════════════
class ReviewModelTests(FixtureMixin, TestCase):

    def test_database_rejects_stars_outside_1_to_5(self):
        # محتاج قيد review_stars_1_to_5 (migration reviews.0002)
        for bad_stars in (0, 6, 9):
            with self.subTest(stars=bad_stars):
                order = self.make_order()
                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        Review.objects.create(
                            order=order,
                            customer=order.customer,
                            technician=order.technician,
                            stars=bad_stars,
                        )

    def test_only_one_review_per_order(self):
        order = self.make_order()
        self.make_review(order)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Review.objects.create(
                    order=order,
                    customer=order.customer,
                    technician=order.technician,
                    stars=1,
                )


# ═════════════════════════════════════════════
# 3) الـ API
# ═════════════════════════════════════════════
class ReviewAPITests(FixtureMixin, APITestCase):

    def setUp(self):
        self.order = self.make_order()
        self.list_url = reverse('review-list')

    def detail_url(self, review):
        return reverse('review-detail', args=[review.pk])

    def post_review(self, order=None, **extra):
        payload = {'order': (order or self.order).pk, 'stars': 5, 'comment': 'ممتاز'}
        payload.update(extra)
        return self.client.post(self.list_url, payload, format='json')

    @staticmethod
    def result_ids(response):
        data = response.data
        results = data['results'] if isinstance(data, dict) and 'results' in data else data
        return {item['id'] for item in results}

    # ── الإنشاء ─────────────────────────────────
    def test_customer_can_review_own_completed_order(self):
        self.client.force_authenticate(self.customer)
        response = self.post_review()
        self.assertEqual(response.status_code, 201, response.data)

        review = Review.objects.get(order=self.order)
        self.assertEqual(review.customer_id, self.customer.id)
        self.assertEqual(review.technician_id, self.tech_a.id)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ServiceOrder.Status.REVIEWED)
        self.assertEqual(self.rating_of(self.tech_a), 5.0)

    def test_technician_is_taken_from_the_order_not_from_the_request(self):
        self.client.force_authenticate(self.customer)
        response = self.post_review(technician=self.tech_b.pk, customer=self.customer2.pk)
        self.assertEqual(response.status_code, 201, response.data)
        review = Review.objects.get(order=self.order)
        self.assertEqual(review.technician_id, self.tech_a.id)
        self.assertEqual(review.customer_id, self.customer.id)

    def test_cannot_review_an_order_that_is_not_completed(self):
        order = self.make_order(status=ServiceOrder.Status.IN_PROGRESS)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.post_review(order).status_code, 400)
        self.assertFalse(Review.objects.filter(order=order).exists())

    def test_cannot_review_someone_elses_order(self):
        self.client.force_authenticate(self.customer2)
        self.assertEqual(self.post_review().status_code, 400)
        self.assertFalse(Review.objects.exists())

    def test_cannot_review_the_same_order_twice(self):
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.post_review(stars=5).status_code, 201)
        second = self.post_review(stars=1)
        self.assertEqual(second.status_code, 400)
        self.assertEqual(Review.objects.filter(order=self.order).count(), 1)
        self.assertEqual(self.rating_of(self.tech_a), 5.0)     # المتوسط ما اتأثرش

    def test_cannot_review_an_order_without_technician(self):
        order = self.make_order(technician=None)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.post_review(order).status_code, 400)
        self.assertFalse(Review.objects.exists())

    def test_invalid_stars_are_rejected(self):
        self.client.force_authenticate(self.customer)
        for bad_stars in (0, 6, -1, 'abc'):
            with self.subTest(stars=bad_stars):
                self.assertEqual(self.post_review(stars=bad_stars).status_code, 400)
        self.assertFalse(Review.objects.exists())

    def test_overly_long_comment_is_rejected(self):
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.post_review(comment='x' * 1001).status_code, 400)
        self.assertEqual(self.post_review(comment='x' * 1000).status_code, 201)

    def test_technician_cannot_create_a_review(self):
        self.client.force_authenticate(self.tech_a)
        self.assertEqual(self.post_review().status_code, 403)

    def test_unverified_customer_cannot_create_a_review(self):
        unverified = self._user('rv_unverified', '+201000000107',
                                User.Role.CUSTOMER, verified=False)
        order = self.make_order(customer=unverified)
        self.client.force_authenticate(unverified)
        self.assertEqual(self.post_review(order).status_code, 403)
        self.assertFalse(Review.objects.exists())

    def test_anonymous_gets_401(self):
        self.assertEqual(self.post_review().status_code, 401)

    # ── التعديل ─────────────────────────────────
    def test_customer_can_edit_within_the_window(self):
        review = self.make_review(self.order, stars=5)
        self.client.force_authenticate(self.customer)
        response = self.client.patch(self.detail_url(review), {'stars': 2}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        review.refresh_from_db()
        self.assertEqual(review.stars, 2)
        self.assertEqual(self.rating_of(self.tech_a), 2.0)

    def test_edit_just_inside_the_window_is_allowed(self):
        review = self.make_review(self.order, stars=5)
        Review.objects.filter(pk=review.pk).update(
            created_at=timezone.now() - EDIT_WINDOW + timedelta(minutes=1)
        )
        self.client.force_authenticate(self.customer)
        response = self.client.patch(self.detail_url(review), {'stars': 4}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def test_edit_after_the_window_is_rejected(self):
        review = self.make_review(self.order, stars=5)
        Review.objects.filter(pk=review.pk).update(
            created_at=timezone.now() - EDIT_WINDOW - timedelta(minutes=1)
        )
        self.client.force_authenticate(self.customer)
        response = self.client.patch(self.detail_url(review), {'stars': 1}, format='json')
        self.assertEqual(response.status_code, 400)
        review.refresh_from_db()
        self.assertEqual(review.stars, 5)
        self.assertEqual(self.rating_of(self.tech_a), 5.0)

    def test_another_customer_cannot_edit(self):
        review = self.make_review(self.order, stars=5)
        self.client.force_authenticate(self.customer2)
        response = self.client.patch(self.detail_url(review), {'stars': 1}, format='json')
        self.assertIn(response.status_code, (403, 404))
        review.refresh_from_db()
        self.assertEqual(review.stars, 5)

    def test_technician_cannot_edit_a_review_about_himself(self):
        review = self.make_review(self.order, stars=1)
        self.client.force_authenticate(self.tech_a)
        response = self.client.patch(self.detail_url(review), {'stars': 5}, format='json')
        self.assertEqual(response.status_code, 403)
        review.refresh_from_db()
        self.assertEqual(review.stars, 1)

    def test_review_cannot_be_moved_to_another_order(self):
        review = self.make_review(self.order, stars=5)
        other_order = self.make_order()
        self.client.force_authenticate(self.customer)
        response = self.client.patch(
            self.detail_url(review), {'order': other_order.pk}, format='json'
        )
        self.assertEqual(response.status_code, 400)
        review.refresh_from_db()
        self.assertEqual(review.order_id, self.order.pk)

    # ── الحذف ───────────────────────────────────
    def test_customer_cannot_delete_own_review(self):
        review = self.make_review(self.order)
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.client.delete(self.detail_url(review)).status_code, 403)
        self.assertTrue(Review.objects.filter(pk=review.pk).exists())

    def test_technician_cannot_delete_a_review_about_himself(self):
        review = self.make_review(self.order)
        self.client.force_authenticate(self.tech_a)
        self.assertEqual(self.client.delete(self.detail_url(review)).status_code, 403)
        self.assertTrue(Review.objects.filter(pk=review.pk).exists())

    def test_admin_can_delete_and_everything_is_restored(self):
        review = self.make_review(self.order, stars=1)
        self.assertEqual(self.rating_of(self.tech_a), 1.0)

        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.delete(self.detail_url(review)).status_code, 204)

        self.assertFalse(Review.objects.filter(pk=review.pk).exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ServiceOrder.Status.COMPLETED)
        self.assertEqual(self.rating_of(self.tech_a), 0)

    # ── مين يشوف إيه ────────────────────────────
    def _two_reviews(self):
        r1 = self.make_review(self.order)
        r2 = self.make_review(
            self.make_order(customer=self.customer2, technician=self.tech_b)
        )
        return r1, r2

    def test_customer_sees_only_the_reviews_he_wrote(self):
        r1, r2 = self._two_reviews()
        self.client.force_authenticate(self.customer)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {r1.id})
        self.client.force_authenticate(self.customer2)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {r2.id})

    def test_technician_sees_only_reviews_about_himself(self):
        r1, r2 = self._two_reviews()
        self.client.force_authenticate(self.tech_a)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {r1.id})
        self.client.force_authenticate(self.tech_b)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {r2.id})

    def test_admin_sees_all_reviews(self):
        r1, r2 = self._two_reviews()
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.result_ids(self.client.get(self.list_url)), {r1.id, r2.id})

    # ── الذرّية ─────────────────────────────────
    def test_failure_in_signal_rolls_back_the_whole_review(self):
        self.client.force_authenticate(self.customer)
        with mock.patch(
            'reviews.signals.recalc_technician_rating',
            side_effect=RuntimeError('boom'),
        ):
            with self.assertRaises(RuntimeError):
                self.post_review()

        # لا تقييم ولا تغيير في حالة الطلب ولا في المتوسط
        self.assertFalse(Review.objects.exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, ServiceOrder.Status.COMPLETED)
        self.assertEqual(self.rating_of(self.tech_a), 0)
