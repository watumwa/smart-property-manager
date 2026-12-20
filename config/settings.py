import os
from pathlib import Path

from celery.schedules import crontab
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
SECRET_KEY = os.getenv("SECRET_KEY", "unsafe-development-key-change-me")
DEBUG = os.getenv("DEBUG", "False").lower() == "true"
ALLOWED_HOSTS = [
    x for x in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if x
]
INSTALLED_APPS = [
    "unfold",
    "unfold.contrib.filters",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "accounts",
    "acknowledgements",
    "properties",
    "tenants",
    "movein",
    "rent",
    "payments",
    "operations",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.inactivity.InactivityMiddleware",
    "tenants.portal.PortalBoundary",
    "accounts.boundary.CollectorBoundary",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "tenants.portal.badge",
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"
DB_ENGINE = os.getenv("DB_ENGINE", "sqlite").lower()

if DB_ENGINE == "sqlite":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / os.getenv("SQLITE_NAME", "db.sqlite3"),
        }
    }
elif DB_ENGINE in {"postgres", "postgresql"}:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "smart_property_manager"),
            "USER": os.getenv("DB_USER", "spm_user"),
            "PASSWORD": os.getenv("DB_PASSWORD", "change-this-password"),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5432"),
        }
    }
else:
    raise ValueError("DB_ENGINE must be 'sqlite', 'postgres', or 'postgresql'.")
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TIME_ZONE", "Africa/Kampala")
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/accounts/login/"
SESSION_COOKIE_HTTPONLY = True
IDLE_MINUTES = {
    role: int(os.getenv(f"IDLE_{role}_MINUTES", default))
    for role, default in {
        "ADMIN": 15, "MANAGER": 15, "STAFF": 20, "COLLECTOR": 10, "TENANT": 30,
    }.items()
}
if min(IDLE_MINUTES.values()) <= 2:
    raise ValueError("Inactivity limits must exceed the two-minute warning period.")
CSRF_COOKIE_HTTPONLY = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

CELERY_TIMEZONE = TIME_ZONE
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0")
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", CELERY_BROKER_URL)
CELERY_BEAT_SCHEDULE = {
    "generate-current-rent-each-day": {
        "task": "rent.tasks.generate_current_month_rent",
        "schedule": crontab(hour=0, minute=5),
    },
    "assess-daily-late-fees": {
        "task": "rent.tasks.assess_current_late_fees",
        "schedule": crontab(hour=0, minute=15),
    },
}

RENT_PROVIDER = os.getenv("RENT_PROVIDER", "")
RENT_MERCHANT = os.getenv("RENT_MERCHANT", "")
CELERY_BEAT_SCHEDULE["mobile-status"] = {
    "task": "payments.tasks.check_mobile",
    "schedule": 60.0,
}
MESSAGE_TAGS = {40: "danger"}

FLW_SECRET_KEY = os.getenv("FLW_SECRET_KEY", "")
TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID", "")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM = os.getenv("TWILIO_FROM", "")
SMS_ENABLED = os.getenv("SMS_ENABLED", "0") == "1"
CELERY_BEAT_SCHEDULE["rent-sms"] = {
    "task": "tenants.tasks.deliver_reminders",
    "schedule": crontab(minute="*/15", hour="8-18"),
}

UNFOLD = {
    "SITE_TITLE": "Smart Property Manager",
    "SITE_HEADER": "Property administration",
    "SITE_SUBHEADER": "Smart Property Manager",
    "SITE_URL": "/",
    "SITE_SYMBOL": "apartment",
    "SHOW_HISTORY": True,
    "SHOW_VIEW_ON_SITE": True,
    "COLORS": {
        "primary": {
            "50": "oklch(97% 0.012 170)", "100": "oklch(94% 0.025 170)",
            "200": "oklch(88% 0.04 170)", "300": "oklch(79% 0.055 170)",
            "400": "oklch(69% 0.065 170)", "500": "oklch(58% 0.07 170)",
            "600": "oklch(49% 0.065 170)", "700": "oklch(41% 0.055 170)",
            "800": "oklch(34% 0.045 170)", "900": "oklch(27% 0.035 170)",
            "950": "oklch(20% 0.025 170)",
        },
    },
    "SIDEBAR": {"show_search": True, "show_all_applications": True},
}

CELERY_BEAT_SCHEDULE["receipt-sms"] = {"task":"payments.receipt_delivery.deliver_receipts","schedule":60.0}

# Explicit production mode; local development retains its existing defaults.
PRODUCTION = os.getenv("PRODUCTION", "0") == "1"
ALLOWED_HOSTS = [host.strip() for host in ALLOWED_HOSTS if host.strip()]
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if origin.strip()]
MEDIA_ROOT = Path(os.getenv("MEDIA_ROOT", str(BASE_DIR / "media")))
MEDIA_URL = "/media/"
if DATABASES["default"]["ENGINE"] == "django.db.backends.postgresql":
    DATABASES["default"]["OPTIONS"] = {"sslmode": os.getenv("DB_SSLMODE", "prefer")}
    DATABASES["default"]["CONN_MAX_AGE"] = int(os.getenv("DB_CONN_MAX_AGE", "60"))
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
if PRODUCTION:
    from django.core.exceptions import ImproperlyConfigured
    if DEBUG or len(SECRET_KEY) < 50 or SECRET_KEY == "unsafe-development-key-change-me":
        raise ImproperlyConfigured("Production requires DEBUG=False and a strong SECRET_KEY.")
    if DB_ENGINE not in ("postgres", "postgresql") or not all(os.getenv(k) for k in ("DB_HOST","DB_NAME","DB_USER","DB_PASSWORD")):
        raise ImproperlyConfigured("Production requires explicit PostgreSQL credentials.")
    if not ALLOWED_HOSTS or "*" in ALLOWED_HOSTS:
        raise ImproperlyConfigured("Configure explicit ALLOWED_HOSTS.")
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SECURE_REDIRECT_EXEMPT = [r"^healthz/$", r"^readyz/$"]
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = int(os.getenv("HSTS_SECONDS", "3600"))

# Docker collects assets before Northflank injects runtime database credentials.
if PRODUCTION or os.getenv("BUILD_STATIC_MANIFEST") == "1":
    STORAGES = {"default":{"BACKEND":"django.core.files.storage.FileSystemStorage"},"staticfiles":{"BACKEND":"whitenoise.storage.CompressedManifestStaticFilesStorage"}}

