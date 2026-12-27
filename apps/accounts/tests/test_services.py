from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import OTPVerification, User
from apps.accounts.services import otp

from .factories import ACCOUNT_EMAIL, ACCOUNT_PASSWORD, create_verified_user


class UserModelTests(TestCase):
    def test_user_manager_normalizes_email(self):
        user = create_verified_user(" " + ACCOUNT_EMAIL.upper() + " ")

        self.assertEqual(user.email, ACCOUNT_EMAIL)
        self.assertTrue(user.check_password(ACCOUNT_PASSWORD))
        self.assertEqual(User.objects.get_by_natural_key(ACCOUNT_EMAIL.upper()), user)

    def test_database_rejects_email_that_differs_only_in_case(self):
        create_verified_user()

        with self.assertRaises(IntegrityError), transaction.atomic():
            User.objects.create(email=ACCOUNT_EMAIL.upper())

    def test_superuser_is_verified_and_can_access_admin(self):
        user = User.objects.create_superuser("admin@example.com", ACCOUNT_PASSWORD)

        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertTrue(user.is_active)
        self.assertIsNotNone(user.email_verified_at)


class OTPServiceTests(TestCase):
    purpose = OTPVerification.Purpose.VERIFY_EMAIL

    def setUp(self):
        self.user = create_verified_user()

    def issue(self, number=42, *, purpose=None):
        with transaction.atomic(), patch("apps.accounts.services.otp.randbelow", return_value=number):
            user = User.objects.select_for_update().get(pk=self.user.pk)
            return otp.issue_code(user, purpose or self.purpose)

    def consume(self, code, *, purpose=None):
        with transaction.atomic():
            user = User.objects.select_for_update().get(pk=self.user.pk)
            return otp.consume_code(user, purpose or self.purpose, code)

    def test_code_retains_leading_zeroes_and_is_stored_as_a_hash(self):
        challenge, code = self.issue()

        self.assertEqual(code, "000042")
        self.assertNotEqual(challenge.code_hash, code)
        self.assertTrue(self.consume(code))
        challenge.refresh_from_db()
        self.assertIsNotNone(challenge.consumed_at)
        self.assertFalse(self.consume(code))

    def test_code_expires_at_its_deadline(self):
        challenge, code = self.issue()

        with patch("apps.accounts.services.otp.timezone.now", return_value=challenge.expires_at):
            self.assertFalse(self.consume(code))

        challenge.refresh_from_db()
        self.assertEqual(challenge.attempts, 0)
        self.assertIsNone(challenge.consumed_at)

    def test_wrong_attempts_lock_the_challenge(self):
        challenge, code = self.issue()
        for _ in range(settings.OTP_MAX_ATTEMPTS):
            self.assertFalse(self.consume("123456"))

        self.assertFalse(self.consume(code))
        challenge.refresh_from_db()
        self.assertEqual(challenge.attempts, settings.OTP_MAX_ATTEMPTS)
        self.assertIsNone(challenge.consumed_at)

    def test_resend_cooldown_and_replacement(self):
        challenge, old_code = self.issue()
        self.assertIsNone(self.issue(number=73))
        OTPVerification.objects.filter(pk=challenge.pk).update(
            updated_at=timezone.now() - timedelta(seconds=settings.OTP_RESEND_SECONDS + 1)
        )

        replaced, new_code = self.issue(number=73)

        self.assertEqual(replaced.pk, challenge.pk)
        self.assertFalse(self.consume(old_code))
        self.assertTrue(self.consume(new_code))

    def test_verification_and_password_reset_codes_have_separate_purposes(self):
        _, verification_code = self.issue()
        reset_purpose = OTPVerification.Purpose.RESET_PASSWORD
        _, reset_code = self.issue(number=73, purpose=reset_purpose)

        self.assertFalse(self.consume(verification_code, purpose=reset_purpose))
        self.assertFalse(self.consume(reset_code))
        self.assertTrue(self.consume(verification_code))
        self.assertTrue(self.consume(reset_code, purpose=reset_purpose))

    @patch("apps.accounts.services.otp.deliver_email", return_value=False)
    def test_failed_delivery_invalidates_the_issued_code(self, deliver_email):
        challenge, code = self.issue()

        otp.send_code((challenge, code))

        deliver_email.assert_called_once()
        challenge.refresh_from_db()
        self.assertIsNotNone(challenge.consumed_at)
        self.assertFalse(self.consume(code))
