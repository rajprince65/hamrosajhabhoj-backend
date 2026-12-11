"""
Django settings for Sajha Bhoj project.

Restaurant Management System (SaaS)
Multi-tenant architecture
"""

from pathlib import Path
from datetime import timedelta
import os

from dotenv import load_dotenv


# ============================================================
# BASE DIRECTORY
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent


# ============================================================
# ENVIRONMENT VARIABLES
# ============================================================

load_dotenv(BASE_DIR / ".env")


# ============================================================
# SECURITY
# ============================================================

SECRET_KEY = os.getenv(
    "SECRET_KEY",
    "django-insecure-development-key-change-this"
)

DEBUG = os.getenv("DEBUG", "False").lower() == "true"

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("ALLOWED_HOSTS", "").split(",")
    if host.strip()
] or ["localhost", "127.0.0.1"]  # dev fallback if .env is ever missing/blank

# ============================================================
# APPLICATION DEFINITION
# ============================================================

INSTALLED_APPS = [

    "daphne",   # ASGI server for Django Channels
    "channels",

    # --------------------------------------------------------
    # Django Built-in Applications
    # --------------------------------------------------------

    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    # PostgreSQL specific features
    "django.contrib.postgres",

    # --------------------------------------------------------
    # Third-party Applications
    # --------------------------------------------------------

    "rest_framework",
    "corsheaders",

    # --------------------------------------------------------
    # Sajha Bhoj Applications
    # --------------------------------------------------------

    "accounts.apps.AccountsConfig",
    "menu",
    "orders",
    "inventory",
    "dues",
    "expenses",
    "calendar_app",
    "dashboard",
    "table_management",
    "resturents",
    "billing",
    "usage",
    "room",

    # Attendance and payroll management apps.
    # Must use the full dotted path matching each AppConfig.name so Django
    # loads the correct config and all cross-app imports resolve properly.
    "attendance_system.common",
    "attendance_system.employees",
    "attendance_system.attendance",
    "attendance_system.leave",
    "attendance_system.payroll",
    "reports",
    
]

REDIS_URL = os.getenv("REDIS_URL")
USE_REDIS_CHANNEL_LAYER = os.getenv(
    "USE_REDIS_CHANNEL_LAYER", "false"
).lower() in {"1", "true", "yes", "on"}

CHANNEL_LAYERS = {
    "default": (
        {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [{
                    "address": REDIS_URL,
                    "socket_connect_timeout": 5,
                    "socket_timeout": 10,
                    "retry_on_timeout": True,
                    "health_check_interval": 30,
                }],
            },
        }
        if USE_REDIS_CHANNEL_LAYER and REDIS_URL
        else {"BACKEND": "channels.layers.InMemoryChannelLayer"}
    )
}


# ============================================================
# MIDDLEWARE
# ============================================================

MIDDLEWARE = [

    "django.middleware.security.SecurityMiddleware",

    # CORS middleware should be placed before CommonMiddleware
    "corsheaders.middleware.CorsMiddleware",

    "django.contrib.sessions.middleware.SessionMiddleware",

    "django.middleware.common.CommonMiddleware",

    "django.middleware.csrf.CsrfViewMiddleware",

    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.TenantMiddleware",

    "django.contrib.messages.middleware.MessageMiddleware",

    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


# ============================================================
# URL CONFIGURATION
# ============================================================

ROOT_URLCONF = "config.urls"


# ============================================================
# TEMPLATES
# ============================================================

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",

        "DIRS": [
            BASE_DIR / "templates",
        ],

        "APP_DIRS": True,

        "OPTIONS": {
            "context_processors": [

                "django.template.context_processors.request",

                "django.contrib.auth.context_processors.auth",

                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]


# ============================================================
# WSGI / ASGI
# ============================================================

WSGI_APPLICATION = "config.wsgi.application"

ASGI_APPLICATION = "config.asgi.application"


# ============================================================
# DATABASE
# Local development defaults to SQLite unless PostgreSQL is
# explicitly configured through environment variables.
# ============================================================

DB_ENGINE = os.getenv("DB_ENGINE", "sqlite").lower()

if DB_ENGINE in {"postgres", "postgresql", "psycopg", "psycopg2"}:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",

            "NAME": os.getenv(
                "DB_NAME",
                "sajha_bhoj_db"
            ),

            "USER": os.getenv(
                "DB_USER",
                "sajha_bhoj_user"
            ),

            "PASSWORD": os.getenv(
                "DB_PASSWORD",
                ""
            ),

            "HOST": os.getenv(
                "DB_HOST",
                "127.0.0.1"
            ),

            "PORT": os.getenv(
                "DB_PORT",
                "5432"
            ),

            # CONN_MAX_AGE=0: close the DB connection at the end of every request.
            # In development (especially with Daphne/ASGI + WebSockets), keeping
            # connections alive (>0) causes rapid pool exhaustion because each
            # ASGI worker thread holds its own persistent connection.
            # Switch back to 60 (or higher) only in production behind a proper
            # connection pooler such as PgBouncer.
            "CONN_MAX_AGE": 0,
            "CONN_HEALTH_CHECKS": True,
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }


# ============================================================
# CUSTOM USER MODEL
# ============================================================

AUTH_USER_MODEL = "accounts.User"

# Host adapters used by the reusable attendance app. Other host projects can
# point these at their own tenant model, request tenant resolver and RBAC check.
ATTENDANCE_TENANT_MODEL = os.getenv("ATTENDANCE_TENANT_MODEL", "resturents.Restaurant")
ATTENDANCE_TENANT_RESOLVER = os.getenv(
    "ATTENDANCE_TENANT_RESOLVER",
    "accounts.attendance_adapters.attendance_tenant_resolver",
)
ATTENDANCE_PERMISSION_CHECKER = os.getenv(
    "ATTENDANCE_PERMISSION_CHECKER",
    "accounts.attendance_adapters.attendance_permission_checker",
)


# ============================================================
# PASSWORD VALIDATION
# ============================================================

AUTH_PASSWORD_VALIDATORS = [

    {
        "NAME":
            "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },

    {
        "NAME":
            "django.contrib.auth.password_validation.MinimumLengthValidator",
    },

    {
        "NAME":
            "django.contrib.auth.password_validation.CommonPasswordValidator",
    },

    {
        "NAME":
            "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# ============================================================
# INTERNATIONALIZATION
# ============================================================

LANGUAGE_CODE = "en-us"

# Nepal Standard Time
TIME_ZONE = "Asia/Kathmandu"

USE_I18N = True

USE_TZ = True


# ============================================================
# STATIC FILES
# ============================================================

STATIC_URL = "/static/"

STATIC_ROOT = BASE_DIR / "staticfiles"

STATICFILES_DIRS = [
    BASE_DIR / "static",
]


# ============================================================
# MEDIA FILES
# ============================================================

MEDIA_URL = "/media/"

MEDIA_ROOT = BASE_DIR / "media"


# ============================================================
# DEFAULT PRIMARY KEY
# ============================================================

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# ============================================================
# DJANGO REST FRAMEWORK
# ============================================================

REST_FRAMEWORK = {

    # --------------------------------------------------------
    # Authentication
    # --------------------------------------------------------

    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],

    # --------------------------------------------------------
    # Permissions
    # --------------------------------------------------------

    # All API endpoints require authentication by default.
    #
    # For public endpoints such as login/register,
    # explicitly use AllowAny.
    #
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],

    # --------------------------------------------------------
    # Pagination
    # --------------------------------------------------------

    "DEFAULT_PAGINATION_CLASS":
        "rest_framework.pagination.PageNumberPagination",

    "PAGE_SIZE": 20,

    # --------------------------------------------------------
    # API Format
    # --------------------------------------------------------

    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
}


# ============================================================
# JWT AUTHENTICATION
# ============================================================

SIMPLE_JWT = {

    # Access token lifetime
    "ACCESS_TOKEN_LIFETIME": timedelta(
        minutes=30
    ),

    # Refresh token lifetime
    "REFRESH_TOKEN_LIFETIME": timedelta(
        days=7
    ),

    # Generate a new refresh token when refreshing
    "ROTATE_REFRESH_TOKENS": True,

    # Blacklist old refresh token
    "BLACKLIST_AFTER_ROTATION": True,

    # Update user's last login
    "UPDATE_LAST_LOGIN": True,

    # JWT signing algorithm
    "ALGORITHM": "HS256",

    # Use Django SECRET_KEY to sign JWT
    "SIGNING_KEY": SECRET_KEY,

    # Authentication header
    #
    # Example:
    # Authorization: Bearer <access_token>
    #
    "AUTH_HEADER_TYPES": (
        "Bearer",
    ),

    # User identifier inside JWT
    "USER_ID_FIELD": "id",

    "USER_ID_CLAIM": "user_id",

    # Access token class
    "AUTH_TOKEN_CLASSES": (
        "rest_framework_simplejwt.tokens.AccessToken",
    ),
}


# ============================================================
# CORS CONFIGURATION
# ============================================================

# Development frontend URLs
CORS_ALLOWED_ORIGINS = [

    "http://localhost:3000",

    "http://127.0.0.1:3000",

    "http://localhost:3001",

    "http://127.0.0.1:3001",
]


# Allow cookies/credentials when required
CORS_ALLOW_CREDENTIALS = True


# ============================================================
# CSRF CONFIGURATION
# ============================================================

CSRF_TRUSTED_ORIGINS = [

    "http://localhost:3000",

    "http://127.0.0.1:3000",

    "http://localhost:3001",

    "http://127.0.0.1:3001",
]


# ============================================================
# EMAIL CONFIGURATION
# ============================================================

# Development email backend.
#
# Emails will appear in the terminal instead of
# actually being sent.

EMAIL_BACKEND = (
    "django.core.mail.backends.console.EmailBackend"
)


# ============================================================
# LOGIN / LOGOUT
# ============================================================

LOGIN_URL = "/admin/login/"

LOGIN_REDIRECT_URL = "/"

LOGOUT_REDIRECT_URL = "/"


# ============================================================
# SECURITY SETTINGS
# ============================================================

# Prevent JavaScript from accessing session cookies
SESSION_COOKIE_HTTPONLY = True

# Prevent the website from being embedded in an iframe
X_FRAME_OPTIONS = "DENY"


# ============================================================
# DEVELOPMENT SECURITY SETTINGS
# ============================================================

# These should remain False during local HTTP development.

SECURE_SSL_REDIRECT = False

SESSION_COOKIE_SECURE = False

CSRF_COOKIE_SECURE = False


# ============================================================
# PRODUCTION SECURITY
# ============================================================

# When deploying Sajha Bhoj with HTTPS, enable these settings.

# SECURE_SSL_REDIRECT = True
# SESSION_COOKIE_SECURE = True
# CSRF_COOKIE_SECURE = True
# SECURE_HSTS_SECONDS = 31536000
# SECURE_HSTS_INCLUDE_SUBDOMAINS = True
# SECURE_HSTS_PRELOAD = True


# ============================================================
# FILE UPLOAD SETTINGS
# ============================================================

FILE_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024

DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024


# ============================================================
# LOGGING
# ============================================================

LOGGING = {

    "version": 1,

    "disable_existing_loggers": False,

    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },

    "root": {
        "handlers": [
            "console"
        ],

        "level": "INFO",
    },
}

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
