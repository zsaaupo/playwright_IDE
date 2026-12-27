from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse

from apps.accounts.models import UserPreference

from .factories import ACCOUNT_EMAIL, ACCOUNT_PASSWORD, NEW_PASSWORD, create_verified_user, latest_code


class AccountScreenTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_public_account_screens_render(self):
        screens = {
            "login": "Sign in",
            "signup": "Create your account",
            "verify-otp": "Verify your email",
            "resend-otp": "Resend verification code",
            "forgot-password": "Recover your account",
            "reset-password": "Reset your password",
        }
        for name, heading in screens.items():
            with self.subTest(screen=name):
                self.assertContains(self.client.get(reverse(f"accounts:{name}")), heading)

    def test_register_verify_and_sign_in_using_forms(self):
        signup = self.client.post(
            reverse("accounts:signup"), {"email": ACCOUNT_EMAIL, "password": ACCOUNT_PASSWORD}
        )
        self.assertRedirects(signup, reverse("accounts:verify-otp"))
        verify_page = self.client.get(reverse("accounts:verify-otp"))
        self.assertEqual(verify_page.context["form"].initial["email"], ACCOUNT_EMAIL)
        verification = self.client.post(
            reverse("accounts:verify-otp"), {"email": ACCOUNT_EMAIL, "code": latest_code()}
        )
        self.assertRedirects(verification, reverse("accounts:login"))
        login = self.client.post(
            reverse("accounts:login"), {"email": ACCOUNT_EMAIL, "password": ACCOUNT_PASSWORD}
        )

        self.assertRedirects(login, reverse("accounts:workspace"))
        self.assertContains(self.client.get(reverse("accounts:workspace")), ACCOUNT_EMAIL)

    def test_forgot_and_reset_forms_allow_sign_in_with_new_password(self):
        create_verified_user()
        recovery = self.client.post(reverse("accounts:forgot-password"), {"email": ACCOUNT_EMAIL})
        self.assertRedirects(recovery, reverse("accounts:reset-password"))
        reset = self.client.post(
            reverse("accounts:reset-password"),
            {"email": ACCOUNT_EMAIL, "code": latest_code(), "new_password": NEW_PASSWORD},
        )
        self.assertRedirects(reset, reverse("accounts:login"))
        login = self.client.post(
            reverse("accounts:login"), {"email": ACCOUNT_EMAIL, "password": NEW_PASSWORD}
        )

        self.assertRedirects(login, reverse("accounts:workspace"))

    def test_profile_and_password_forms_persist_changes_and_render_feedback(self):
        user = create_verified_user()
        self.client.force_login(user)
        profile_url = reverse("accounts:profile")
        profile = self.client.post(profile_url, {"first_name": "Morgan", "last_name": "", "theme": "dark"})
        self.assertRedirects(profile, profile_url)
        self.assertEqual(UserPreference.objects.get(user=user).theme, "dark")
        self.assertContains(self.client.get(profile_url), 'data-theme="dark"')

        change_url = reverse("accounts:change-password")
        self.assertContains(self.client.get(change_url), "Change your password")
        change = self.client.post(
            change_url, {"current_password": ACCOUNT_PASSWORD, "new_password": NEW_PASSWORD}
        )
        self.assertRedirects(change, profile_url)
        user.refresh_from_db()
        self.assertTrue(user.check_password(NEW_PASSWORD))

    def test_workspace_redirects_anonymous_users_and_logout_is_post_only(self):
        workspace = reverse("accounts:workspace")
        login = reverse("accounts:login")
        self.assertRedirects(self.client.get(workspace), f"{login}?next=/", fetch_redirect_response=False)
        self.client.force_login(create_verified_user())
        logout = reverse("accounts:logout")

        self.assertEqual(self.client.get(logout).status_code, 405)
        self.assertEqual(self.client.get(workspace).status_code, 200)
        self.assertRedirects(self.client.post(logout), login)
        self.assertEqual(self.client.get(workspace).status_code, 302)

    def test_browser_form_rejects_missing_csrf_token(self):
        client = Client(enforce_csrf_checks=True)

        response = client.post(
            reverse("accounts:login"), {"email": ACCOUNT_EMAIL, "password": ACCOUNT_PASSWORD}
        )

        self.assertContains(response, "Request expired", status_code=403)
