"""Development settings for the local eQA application."""

import os
import re
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_list(name, default=""):
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


def env_flag(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in {"true", "1", "yes"}


SECRET_KEY = os.getenv("SECRET_KEY", "")
if not SECRET_KEY or SECRET_KEY.startswith("replace-with-"):
    raise ImproperlyConfigured("Set a unique SECRET_KEY in .env.")

DEBUG = env_flag("DEBUG", True)
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "apps.common",
    "apps.accounts",
    "apps.agents",
    "apps.openai",
    "apps.anthropic",
    "apps.gemini",
    "apps.copilot",
    "apps.projects",
    "apps.execution",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "eQA_IDE.urls"
ASGI_APPLICATION = "eQA_IDE.asgi.application"
WSGI_APPLICATION = "eQA_IDE.wsgi.application"
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
TERMINAL_ENABLED = env_flag("TERMINAL_ENABLED")
TERMINAL_BACKEND = os.getenv("EQA_TERMINAL_BACKEND", "native").strip().lower()
TERMINAL_OWNER_ID = os.getenv("EQA_TERMINAL_OWNER_ID", "").strip()
TERMINAL_ORIGIN = os.getenv("TERMINAL_ORIGIN", "http://127.0.0.1:8000")
TERMINAL_PODMAN_MACHINE = os.getenv("EQA_TERMINAL_PODMAN_MACHINE", "podman-machine-default").strip()

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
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

DATABASE_SCHEMA = os.getenv("EQA_DB_SCHEMA", "").strip()
if DATABASE_SCHEMA and not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", DATABASE_SCHEMA):
    raise ImproperlyConfigured("EQA_DB_SCHEMA must be a lowercase PostgreSQL identifier.")

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("EQA_DB_NAME", "eqa_ide"),
        "USER": os.getenv("DB_USER", "eqa"),
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST", "127.0.0.1"),
        "PORT": os.getenv("DB_PORT", "5432"),
    }
}
if DATABASE_SCHEMA:
    DATABASES["default"]["OPTIONS"] = {"options": f"-c search_path={DATABASE_SCHEMA}"}

AUTH_USER_MODEL = "accounts.User"
AUTHENTICATION_BACKENDS = ["apps.accounts.backends.VerifiedEmailBackend"]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:workspace"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_FAILURE_VIEW = "apps.common.views.csrf_failure"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["apps.common.permissions.IsVerifiedAccount"],
    "EXCEPTION_HANDLER": "apps.common.api.exception_handler",
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "auth-login": "12/min",
        "auth-signup": "8/min",
        "auth-otp": "20/min",
        "auth-recovery": "8/min",
        "auth-password": "8/min",
        "assistant-generate": "8/min",
    },
    "NUM_PROXIES": 0,
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
PRIVATE_STORAGE_ROOT = Path(
    os.getenv("PRIVATE_STORAGE_ROOT") or BASE_DIR / "storage"
).resolve()
WORKSPACE_MAX_FILE_BYTES = 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FILES = None
AI_ASSISTANT_ENABLED = env_flag("EQA_AI_ENABLED", True)
AI_PLAYWRIGHT_SKILL = os.getenv("EQA_AI_PLAYWRIGHT_SKILL", "skills/playwright-tester/SKILL.md").strip()
AI_ENCRYPTION_KEY = os.getenv("EQA_AI_ENCRYPTION_KEY", "").strip()
if not AI_ENCRYPTION_KEY:
    AI_ENCRYPTION_KEY = dotenv_values(BASE_DIR / ".env.ai", interpolate=False).get("EQA_AI_ENCRYPTION_KEY") or ""

SMTP_USERNAME = os.getenv("EMAIL_HOST_USER", "")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL") or SMTP_USERNAME or "eQA <eqa@localhost>"
MAILERS = {"default": {"BACKEND": "django.core.mail.backends.console.EmailBackend"}}
if env_flag("EQA_USE_SMTP"):
    MAILERS = {
        "default": {
            "BACKEND": "django.core.mail.backends.smtp.EmailBackend",
            "OPTIONS": {
                "host": os.getenv("EMAIL_HOST", "localhost"),
                "port": int(os.getenv("EMAIL_PORT", "587")),
                "username": SMTP_USERNAME,
                "password": os.getenv("EMAIL_HOST_PASSWORD", ""),
                "use_tls": env_flag("EMAIL_USE_TLS", True),
                "use_ssl": env_flag("EMAIL_USE_SSL"),
                "timeout": float(os.getenv("EMAIL_TIMEOUT", "10")),
            },
        },
    }

OTP_TTL_SECONDS = 10 * 60
OTP_RESEND_SECONDS = 60
OTP_MAX_ATTEMPTS = 5

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"standard": {"format": "{asctime} {levelname} {name} {message}", "style": "{"}},
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "standard"},
    },
    "root": {"handlers": ["console"], "level": os.getenv("LOG_LEVEL", "INFO")},
}
