from smtplib import SMTPAuthenticationError
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import ContentFile
from django.db import OperationalError
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from rest_framework.exceptions import NotAuthenticated, ValidationError

from apps.accounts.models import OTPVerification, User, UserPreference
from apps.common.api import error_payload, exception_handler
from apps.common.email import deliver_email
from apps.common.permissions import IsVerifiedAccount
from apps.common.storage import PrivateFileStorage
from apps.projects.models import Project, ProjectRevision, ProjectSettings, ProjectTarget


class ApiErrorsTests(SimpleTestCase):
    def test_authentication_error_uses_standard_envelope(self):
        response = exception_handler(NotAuthenticated("Sign in first."), {})

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data, error_payload("not_authenticated", "Sign in first."))

    def test_validation_error_preserves_field_names(self):
        response = exception_handler(ValidationError({"name": ["This field is required."]}), {})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"]["code"], "invalid_input")
        self.assertEqual(response.data["error"]["fields"], {"name": ["This field is required."]})

    def test_non_field_errors_are_grouped(self):
        response = exception_handler(ValidationError(["Submit an object."]), {})

        self.assertEqual(response.data["error"]["fields"], {"non_field_errors": ["Submit an object."]})

    def test_unexpected_error_remains_unhandled(self):
        self.assertIsNone(exception_handler(RuntimeError("Unexpected failure"), {}))


class VerifiedAccountPermissionTests(SimpleTestCase):
    def test_requires_active_and_verified_account(self):
        permission = IsVerifiedAccount()
        users = (
            (AnonymousUser(), False),
            (SimpleNamespace(is_authenticated=True, is_active=True, email_verified_at=None), False),
            (SimpleNamespace(is_authenticated=True, is_active=False, email_verified_at=object()), False),
            (SimpleNamespace(is_authenticated=True, is_active=True, email_verified_at=object()), True),
        )
        for user, allowed in users:
            with self.subTest(user=user):
                result = permission.has_permission(SimpleNamespace(user=user), None)
                self.assertIs(result, allowed)


class EmailDeliveryTests(SimpleTestCase):
    @patch("apps.common.email.EmailMessage")
    def test_reports_success_when_backend_accepts_the_message(self, message):
        message.return_value.send.return_value = 1

        self.assertTrue(deliver_email("Verification", "Synthetic message", "qa@example.com"))
        message.assert_called_once_with("Verification", "Synthetic message", to=["qa@example.com"])
        message.return_value.send.assert_called_once_with()

    @patch("apps.common.email.EmailMessage")
    def test_logs_only_type_and_code_for_smtp_failure(self, message):
        message.return_value.send.side_effect = SMTPAuthenticationError(535, b"private SMTP reply")

        with self.assertLogs("apps.common.email", level="WARNING") as logs:
            self.assertFalse(deliver_email("Verification", "Private body", "qa@example.com"))

        self.assertIn("SMTP 535", logs.output[0])
        self.assertNotIn("private SMTP reply", logs.output[0])
        self.assertNotIn("qa@example.com", logs.output[0])
        self.assertNotIn("Private body", logs.output[0])

    @patch("apps.common.email.EmailMessage")
    def test_returns_false_when_backend_sends_no_message(self, message):
        message.return_value.send.return_value = 0

        with self.assertLogs("apps.common.email", level="WARNING"):
            self.assertFalse(deliver_email("Verification", "Synthetic message", "qa@example.com"))

    @patch("apps.common.email.EmailMessage")
    def test_returns_false_when_connection_fails(self, message):
        message.return_value.send.side_effect = ConnectionError("private hostname")

        with self.assertLogs("apps.common.email", level="WARNING") as logs:
            self.assertFalse(deliver_email("Verification", "Synthetic message", "qa@example.com"))

        self.assertIn("ConnectionError", logs.output[0])
        self.assertNotIn("private hostname", logs.output[0])


class PrivateFileStorageTests(SimpleTestCase):
    def test_saves_under_private_root_without_public_url(self):
        with TemporaryDirectory() as directory, override_settings(PRIVATE_STORAGE_ROOT=directory):
            storage = PrivateFileStorage()
            name = storage.save("uploads/sample.txt", ContentFile(b"sample"))

            self.assertEqual(name, "uploads/sample.txt")
            with storage.open(name) as file:
                self.assertEqual(file.read(), b"sample")
            with self.assertRaises(NotImplementedError):
                storage.url(name)
            with self.assertRaises(SuspiciousFileOperation):
                storage.path("../outside.txt")


class DatabaseHealthTests(SimpleTestCase):
    @patch("apps.common.views.connection")
    def test_reports_ready_without_caching(self, connection):
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = ("public",)

        response = self.client.get(reverse("health"))

        self.assertEqual(response.json(), {"status": "ok"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])

    @patch("apps.common.views.connection")
    def test_reports_unavailable_without_leaking_database_error(self, connection):
        connection.cursor.side_effect = OperationalError("private database details")

        with self.assertLogs("apps.common.views", level="WARNING"):
            response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})

    @patch("apps.common.views.connection")
    def test_missing_schema_is_unavailable(self, connection):
        connection.cursor.return_value.__enter__.return_value.fetchone.return_value = (None,)

        with self.assertLogs("apps.common.views", level="WARNING"):
            response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})

    def test_rejects_post(self):
        self.assertEqual(self.client.post(reverse("health")).status_code, 405)


class AdminRegistrationTests(SimpleTestCase):
    def test_all_concrete_application_models_are_registered(self):
        models = (User, UserPreference, OTPVerification, Project, ProjectTarget, ProjectSettings, ProjectRevision)
        for model in models:
            with self.subTest(model=model.__name__):
                self.assertTrue(admin.site.is_registered(model))

    def test_otp_hash_is_excluded_from_admin_fields(self):
        self.assertNotIn("code_hash", admin.site.get_model_admin(OTPVerification).fields)
