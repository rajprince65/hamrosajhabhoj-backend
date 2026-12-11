from django.urls import path, include
from rest_framework.routers import DefaultRouter
from rest_framework_simplejwt.views import TokenRefreshView

from .views import (
    LoginView,
    MeView,
    PlatformRestaurantViewSet,
    RestaurantPermissionListView,
    RestaurantRoleViewSet,
    RestaurantUserViewSet,
)

# Restaurant-scoped RBAC endpoints
restaurant_router = DefaultRouter()
restaurant_router.register(r"users", RestaurantUserViewSet, basename="restaurant-users")
restaurant_router.register(r"roles", RestaurantRoleViewSet, basename="restaurant-roles")

# Platform-level endpoints (Super User only)
platform_router = DefaultRouter()
platform_router.register(r"restaurants", PlatformRestaurantViewSet, basename="platform-restaurants")

urlpatterns = [
    # Auth
    path("login/", LoginView.as_view(), name="auth-login"),
    path("refresh/", TokenRefreshView.as_view(), name="auth-refresh"),
    path("me/", MeView.as_view(), name="auth-me"),

    # Restaurant-scoped management
    path("restaurant/", include(restaurant_router.urls)),
    path("restaurant/permissions/", RestaurantPermissionListView.as_view(), name="restaurant-permissions"),

    # Platform management (Super User only)
    path("platform/", include(platform_router.urls)),
]