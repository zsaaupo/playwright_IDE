"""Developer-run tests with isolated PostgreSQL storage and in-memory email."""

import os
from uuid import uuid4

from django.core.exceptions import ImproperlyConfigured

from .settings import *  # noqa: F403

database = DATABASES["default"]  # noqa: F405
test_database_name = os.getenv("EQA_TEST_DB_NAME", "").strip()
if test_database_name:
    if test_database_name in {database["NAME"], "postgres", "template0", "template1"}:
        raise ImproperlyConfigured("Choose a dedicated PostgreSQL database for eQA tests.")
    database = {
        **database,
        "NAME": test_database_name,
        "OPTIONS": {},
        "TEST": {"NAME": test_database_name},
    }
else:
    TEST_SCHEMA = f"eqa_test_{uuid4().hex}"
    database = {
        **database,
        "ENGINE": "eQA_IDE.test_postgresql",
        "OPTIONS": {**database.get("OPTIONS", {}), "options": f"-c search_path={TEST_SCHEMA}"},
        "TEST": {"NAME": database["NAME"]},
    }

DATABASES = {"default": database}
TERMINAL_BACKEND = "native"
MAILERS = {"default": {"BACKEND": "django.core.mail.backends.locmem.EmailBackend"}}
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "eqa-tests",
    },
}
