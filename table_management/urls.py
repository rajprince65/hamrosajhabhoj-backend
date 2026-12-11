from rest_framework.routers import DefaultRouter

from .views import FloorViewSet, TableViewSet

router = DefaultRouter()
router.register(r"floors", FloorViewSet, basename="floor")
router.register(r"tables", TableViewSet, basename="table")

urlpatterns = router.urls