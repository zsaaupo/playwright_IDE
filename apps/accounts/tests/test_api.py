from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase
from rest_framework.throttling import ScopedRateThrottle

from apps.accounts.models import OTPVerification, User, UserPreference

from .factories import ACCOUNT_EMAIL, ACCOUNT_PASSWORD, NEW_PASSWORD, create_verified_user, latest_code


def account_url(action):
    return reverse(f"accounts_api:{action}")


class AccountAPITests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def signup(self, client=None, password=ACCOUNT_PASSWORD):
        client = client or self.client
        return client.post(
            account_url("signup"), {"email": ACCOUNT_EMAIL.upper(), "password": password}, format="json"
        )

    def login(self, client=None, password=ACCOUNT_PASSWORD):
        client = client or self.client
        return client.post(
            account_url("login"), {"email": ACCOUNT_EMAIL, "password": password}, format="json"
        )

    def verify(self, code, client=None):
        client = client or self.client
        return client.post(
            account_url("verify-otp"), {"email": ACCOUNT_EMAIL, "code": code}, format="json"
        )

    def test_register_verify_sign_in_and_sign_out(self):
        self.assertEqual(self.signup().status_code, 202)
        self.assertEqual(mail.outbox[0].to, [ACCOUNT_EMAIL])
        user = User.objects.get(email=ACCOUNT_EMAIL)
        self.assertFalse(user.is_active)
        self.assertFalse(user.has_usable_password())
        self.assertEqual(self.login().status_code, 400)

        code = latest_code()
        self.assertEqual(self.verify(code).status_code, 200)
        self.assertEqual(self.verify(code).status_code, 400)
        login = self.login()
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.json()["user"]["email"], ACCOUNT_EMAIL)
        self.assertEqual(self.client.get(account_url("me")).json()["theme"], "system")

        self.assertEqual(self.client.post(account_url("logout")).status_code, 204)
        self.assertEqual(self.client.get(account_url("me")).status_code, 403)

    def test_invalid_signup_returns_validation_error_without_creating_account(self):
        response = self.signup(password="tiny")

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "invalid_input")
        self.assertIn("password", response.json()["error"]["fields"])
        self.assertFalse(User.objects.filter(email=ACCOUNT_EMAIL).exists())
        self.assertEqual(mail.outbox, [])

    def test_verification_and_resend_require_original_signup_session(self):
        self.assertEqual(self.signup().status_code, 202)
        code = latest_code()
        other_client = APIClient()

        mismatch = self.verify(code, other_client)
        resend = other_client.post(account_url("resend-otp"), {"email": ACCOUNT_EMAIL}, format="json")

        self.assertEqual(mismatch.status_code, 400)
        self.assertIn("code", mismatch.json()["error"]["fields"])
        self.assertEqual(resend.status_code, 202)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(self.verify(code).status_code, 200)

    def test_repeated_signup_uses_the_password_from_the_session_that_verifies(self):
        other_client = APIClient()
        self.assertEqual(self.signup().status_code, 202)
        code = latest_code()
        self.assertEqual(self.signup(other_client, password=NEW_PASSWORD).status_code, 202)

        self.assertEqual(self.verify(code, other_client).status_code, 200)

        user = User.objects.get(email=ACCOUNT_EMAIL)
        self.assertTrue(user.check_password(NEW_PASSWORD))
        self.assertFalse(user.check_password(ACCOUNT_PASSWORD))
        self.assertEqual(User.objects.filter(email=ACCOUNT_EMAIL).count(), 1)

    def test_original_session_can_resend_after_cooldown(self):
        self.assertEqual(self.signup().status_code, 202)
        url = account_url("resend-otp")
        payload = {"email": ACCOUNT_EMAIL}

        self.assertEqual(self.client.post(url, payload, format="json").status_code, 202)
        self.assertEqual(len(mail.outbox), 1)
        OTPVerification.objects.filter(user__email=ACCOUNT_EMAIL).update(
            updated_at=timezone.now() - timedelta(seconds=settings.OTP_RESEND_SECONDS + 1)
        )
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 202)

        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(self.verify(latest_code()).status_code, 200)

    def test_password_recovery_revokes_existing_sessions_and_hides_unknown_accounts(self):
        user = create_verified_user()
        signed_in = APIClient()
        self.assertEqual(self.login(signed_in).status_code, 200)
        url = account_url("forgot-password")
        unknown = self.client.post(url, {"email": "unknown@example.com"}, format="json")
        self.assertEqual(mail.outbox, [])
        known = self.client.post(url, {"email": ACCOUNT_EMAIL}, format="json")
        self.assertEqual(known.status_code, 202)
        self.assertEqual(known.json(), unknown.json())

        payload = {"email": ACCOUNT_EMAIL, "code": latest_code(), "new_password": NEW_PASSWORD}
        reset_url = account_url("reset-password")
        self.assertEqual(self.client.post(reset_url, payload, format="json").status_code, 200)
        self.assertEqual(self.client.post(reset_url, payload, format="json").status_code, 400)

        user.refresh_from_db()
        self.assertTrue(user.check_password(NEW_PASSWORD))
        self.assertEqual(signed_in.get(account_url("me")).status_code, 403)
        self.assertEqual(self.login().status_code, 400)
        self.assertEqual(self.login(password=NEW_PASSWORD).status_code, 200)

    def test_profile_patch_persists_preferences_and_rejects_invalid_theme(self):
        user = create_verified_user()
        self.client.force_login(user)
        url = account_url("profile")

        response = self.client.patch(url, {"first_name": "Morgan", "theme": "dark"}, format="json")

        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertEqual(user.first_name, "Morgan")
        self.assertEqual(UserPreference.objects.get(user=user).theme, UserPreference.Theme.DARK)
        self.assertEqual(self.client.get(account_url("me")).json()["theme"], "dark")
        invalid = self.client.patch(url, {"theme": "unknown"}, format="json")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("theme", invalid.json()["error"]["fields"])

    def test_change_password_keeps_current_session_and_cancels_an_outstanding_reset(self):
        user = create_verified_user()
        self.client.force_login(user)
        old_session = APIClient()
        old_session.force_login(user)
        self.client.post(account_url("forgot-password"), {"email": ACCOUNT_EMAIL}, format="json")
        reset = OTPVerification.objects.get(user=user, purpose=OTPVerification.Purpose.RESET_PASSWORD)
        url = account_url("change-password")
        data = {"current_password": "wrong-password", "new_password": NEW_PASSWORD}

        rejected = self.client.post(url, data, format="json")
        self.assertEqual(rejected.status_code, 400)
        self.assertIn("current_password", rejected.json()["error"]["fields"])

        data["current_password"] = ACCOUNT_PASSWORD
        self.assertEqual(self.client.post(url, data, format="json").status_code, 200)
        self.assertEqual(self.client.get(account_url("me")).status_code, 200)
        self.assertEqual(old_session.get(account_url("me")).status_code, 403)
        reset.refresh_from_db()
        self.assertIsNotNone(reset.consumed_at)
        user.refresh_from_db()
        self.assertTrue(user.check_password(NEW_PASSWORD))

    def test_anonymous_and_expired_sessions_cannot_access_protected_routes(self):
        self.assertEqual(self.client.get(account_url("me")).status_code, 403)
        self.assertEqual(self.client.patch(account_url("profile"), {}, format="json").status_code, 403)
        self.assertEqual(self.client.post(account_url("change-password"), {}, format="json").status_code, 403)
        user = create_verified_user()
        self.client.force_login(user)
        session_key = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        Session.objects.filter(session_key=session_key).update(
            expire_date=timezone.now() - timedelta(minutes=1)
        )

        self.assertEqual(self.client.get(account_url("me")).status_code, 403)

    def test_deactivated_account_loses_current_session_and_cannot_sign_in(self):
        user = create_verified_user()
        self.assertEqual(self.login().status_code, 200)
        User.objects.filter(pk=user.pk).update(is_active=False)

        self.assertEqual(self.client.get(account_url("me")).status_code, 403)
        self.assertEqual(self.login().status_code, 400)

    def test_active_but_unverified_account_cannot_sign_in(self):
        User.objects.create_user(email=ACCOUNT_EMAIL, password=ACCOUNT_PASSWORD)

        self.assertEqual(self.login().status_code, 400)

    def test_rejected_new_password_leaves_reset_code_available(self):
        create_verified_user()
        self.client.post(account_url("forgot-password"), {"email": ACCOUNT_EMAIL}, format="json")
        url = account_url("reset-password")
        data = {"email": ACCOUNT_EMAIL, "code": latest_code(), "new_password": "tiny"}

        rejected = self.client.post(url, data, format="json")

        self.assertEqual(rejected.status_code, 400)
        self.assertIn("new_password", rejected.json()["error"]["fields"])
        data["new_password"] = NEW_PASSWORD
        self.assertEqual(self.client.post(url, data, format="json").status_code, 200)

    def test_account_throttle_is_shared_by_api_and_browser_login(self):
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"auth-login": "2/min"}):
            self.assertEqual(self.login(password="wrong-password").status_code, 400)
            html_login = self.client.post(
                reverse("accounts:login"), {"email": ACCOUNT_EMAIL, "password": "wrong-password"}
            )
            self.assertEqual(html_login.status_code, 200)
            throttled = self.login(password="wrong-password")

        self.assertEqual(throttled.status_code, 429)
        self.assertEqual(throttled.json()["error"]["code"], "throttled")
        self.assertIn("Retry-After", throttled.headers)

    def test_anonymous_login_enforces_csrf_and_valid_token_allows_login(self):
        create_verified_user()
        client = APIClient(enforce_csrf_checks=True)
        url = account_url("login")
        payload = {"email": ACCOUNT_EMAIL, "password": ACCOUNT_PASSWORD}

        denied = client.post(url, payload, format="json")
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.json()["error"]["code"], "csrf_failed")

        client.get(reverse("accounts:login"))
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(url, payload, format="json", HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(client.cookies[settings.CSRF_COOKIE_NAME].value, token)
        self.assertEqual(client.post(account_url("logout")).status_code, 403)
