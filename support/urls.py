from rest_framework.routers import SimpleRouter

from .api import (
    SupportAuditLogViewSet,
    SupportCommissionViewSet,
    SupportConversationViewSet,
    SupportOfferViewSet,
    SupportOrderViewSet,
    SupportReviewViewSet,
)

# SimpleRouter: من غير صفحة API root تانية بتتداخل مع اللي في المشروع
router = SimpleRouter()
router.register('orders', SupportOrderViewSet, basename='support-order')
router.register('offers', SupportOfferViewSet, basename='support-offer')
router.register('conversations', SupportConversationViewSet, basename='support-conversation')
router.register('reviews', SupportReviewViewSet, basename='support-review')
router.register('commissions', SupportCommissionViewSet, basename='support-commission')
router.register('audit-log', SupportAuditLogViewSet, basename='support-audit')

urlpatterns = router.urls
