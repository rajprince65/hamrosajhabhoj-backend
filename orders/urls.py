from rest_framework.routers import DefaultRouter
from django.urls import path

from .views import OrderFulfilmentView, OrderViewSet

router = DefaultRouter()
router.register(r"orders", OrderViewSet, basename="order")

urlpatterns = [path("fulfilment/", OrderFulfilmentView.as_view(), name="order-fulfilment")] + router.urls
