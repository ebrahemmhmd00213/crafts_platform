"""
URL configuration for crafts_platform project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from orders.api import ServiceOrderViewSet
from offers.api import OfferViewSet
from commissions.api import CommissionViewSet
from chat.api import ConversationViewSet ,MessageViewSet

router = DefaultRouter()
router.register('orders', ServiceOrderViewSet, basename='order')
router.register('offers', OfferViewSet, basename='offer')
router.register('commissions', CommissionViewSet, basename='commission')
router.register('conversations', ConversationViewSet, basename='conversation')
router.register('messages', MessageViewSet, basename='message')
urlpatterns = [
    path('admin/', admin.site.urls),
     path('api-auth/', include('rest_framework.urls')),
    path('api/', include(router.urls)),
    path('api/auth/', include('accounts.urls')),
    path('api/', include('reviews.urls')),
    path('api/token/', TokenObtainPairView.as_view(), name='token_obtain_pair'),
    path('api/token/refresh/', TokenRefreshView.as_view(), name='token_refresh'),
    path('api/support/', include('support.urls')),
    
] 


urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)