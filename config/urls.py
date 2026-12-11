"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import include, path, re_path
from django.conf import settings
from django.conf.urls.static import static
from django.views.static import serve as media_serve

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/auth/', include('accounts.urls')),
    path("api/", include("table_management.urls")),
    path("api/", include("menu.urls")),
    path("api/", include("inventory.urls")),
    path("api/", include("resturents.urls")),
    path("api/", include("orders.urls")),
    path("api/", include("billing.urls")),
    path("api/", include("dues.urls")),
    path("api/", include("calendar_app.urls")),
    path("api/expenses/", include("expenses.urls")),
    path("api/reports/", include("reports.urls")),
    path("api/usage/", include("usage.urls")),
    path("api/rooms/", include("room.urls", namespace="room")),

    # Attendance and salary management related urls

    path("api/", include("attendance_system.employees.urls")),
    path("api/", include("attendance_system.attendance.urls")),
    path("api/", include("attendance_system.leave.urls")),
    path("api/", include("attendance_system.payroll.urls")),

    # Uploaded media (menu item / variant images). Served by Django itself so
    # images work even when DEBUG is False (e.g. DEBUG missing from .env).
    # In real production, serve MEDIA_ROOT from nginx/S3 and remove this route.
    re_path(
        r"^%s(?P<path>.*)$" % settings.MEDIA_URL.lstrip("/"),
        media_serve,
        {"document_root": settings.MEDIA_ROOT},
    ),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)