"""Production settings. Select with DJANGO_SETTINGS_MODULE."""

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F403

DEBUG = False
TERMINAL_ENABLED = False
if not env_list("ALLOWED_HOSTS"):  # noqa: F405
    raise ImproperlyConfigured("Set ALLOWED_HOSTS for production.")
if not env_flag("EQA_USE_SMTP"):  # noqa: F405
    raise ImproperlyConfigured("Set EQA_USE_SMTP=True and configure SMTP for production.")

SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "eqa_cache",
    },
}
