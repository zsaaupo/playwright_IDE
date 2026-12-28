from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

from django.core.cache import cache
from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.terminal.access import (
    TICKET_LIFETIME,
    claim_ticket,
    issue_ticket,
    local_http_request,
    local_websocket,
    native_terminal_allowed,
    normalized_local_origin,
)

ORIGIN = "http://127.0.0.1:8000"


def fake_user(**changes):
    defaults = {
        "pk": 7, "email": "first@example.com", "is_authenticated": True,
        "is_active": True, "email_verified_at": object(),
    }
    return SimpleNamespace(**(defaults | changes))


@override_settings(
    DEBUG=True, TERMINAL_ENABLED=True, TERMINAL_ORIGIN=ORIGIN,
    AI_ENCRYPTION_KEY="", TERMINAL_OWNER_ID="",
)
class TerminalAccessTests(SimpleTestCase):
    def setUp(self):
        self.platform = SimpleNamespace(name="nt")
        self.is_admin = Mock(return_value=0)
        self.enterContext(patch("apps.terminal.access.os", self.platform))
        self.enterContext(patch(
            "apps.terminal.access.ctypes.windll",
            SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=self.is_admin)),
            create=True,
        ))

    def test_all_verified_accounts_have_the_same_local_terminal_policy(self):
        for account in (fake_user(), fake_user(pk=8, email="second@example.com")):
            with self.subTest(email=account.email):
                self.assertTrue(native_terminal_allowed(account))

    @override_settings(AI_ENCRYPTION_KEY="configured-for-test", TERMINAL_OWNER_ID="7")
    def test_configured_ai_key_restricts_the_terminal_to_the_trusted_operator(self):
        self.assertTrue(native_terminal_allowed(fake_user()))
        self.assertFalse(native_terminal_allowed(fake_user(pk=8)))
        with self.settings(TERMINAL_OWNER_ID=""):
            self.assertFalse(native_terminal_allowed(fake_user()))
        self.is_admin.assert_called_once_with()

    def test_rejects_anonymous_inactive_and_unverified_accounts(self):
        for account in (
            fake_user(is_authenticated=False), fake_user(is_active=False),
            fake_user(email_verified_at=None),
        ):
            with self.subTest(account=account):
                self.assertFalse(native_terminal_allowed(account))
        self.is_admin.assert_not_called()

    def test_rejects_elevated_windows_and_non_windows_hosts(self):
        self.is_admin.return_value = 1
        self.assertFalse(native_terminal_allowed(fake_user()))
        self.platform.name = "posix"
        self.is_admin.reset_mock()
        self.assertFalse(native_terminal_allowed(fake_user()))
        self.is_admin.assert_not_called()

    def test_rejects_disabled_terminal_production_and_invalid_origin(self):
        for flags in (
            {"TERMINAL_ENABLED": False}, {"DEBUG": False},
            {"TERMINAL_ORIGIN": "https://workspace.example.com"},
        ):
            with self.subTest(flags=flags), override_settings(**flags):
                self.assertFalse(native_terminal_allowed(fake_user()))

    @override_settings(ALLOWED_HOSTS=["127.0.0.1", "localhost"])
    def test_http_access_requires_direct_loopback_and_the_configured_origin(self):
        factory = RequestFactory()
        self.assertTrue(local_http_request(factory.post("/", HTTP_HOST="127.0.0.1:8000")))
        for overrides in (
            {"REMOTE_ADDR": "192.0.2.8"}, {"HTTP_HOST": "localhost:8000"},
            {"HTTP_HOST": "127.0.0.1:9000"}, {"HTTP_X_FORWARDED_FOR": "127.0.0.1"},
            {"HTTP_FORWARDED": "for=127.0.0.1"},
        ):
            with self.subTest(overrides=overrides):
                request = factory.post("/", **({"HTTP_HOST": "127.0.0.1:8000"} | overrides))
                self.assertFalse(local_http_request(request))

    def test_websocket_access_rejects_remote_forwarded_or_missing_peers(self):
        self.assertTrue(local_websocket({"client": ("::1", 12345), "headers": []}))
        for scope in (
            {"client": ("192.0.2.8", 12345)},
            {"client": ("127.0.0.1", 12345), "headers": [(b"x-forwarded-for", b"127.0.0.1")]},
            {"client": None},
        ):
            with self.subTest(scope=scope):
                self.assertFalse(local_websocket(scope))

    def test_normalizes_only_loopback_origins(self):
        self.assertEqual(normalized_local_origin("http://LOCALHOST:80/"), "http://localhost")
        self.assertEqual(normalized_local_origin("https://[::1]:8443/"), "https://[::1]:8443")
        for value in (
            "http://localhost:invalid", "http://localhost:0", "http://user@localhost:8000",
            "http://127.0.0.1:8000/path", "http://localhost?query=1", "https://example.com/",
        ):
            with self.subTest(origin=value):
                self.assertEqual(normalized_local_origin(value), "")


class TerminalTicketTests(SimpleTestCase):
    project_id = UUID(int=1)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_ticket_is_bound_to_account_project_and_login_and_can_only_be_used_once(self):
        ticket = issue_ticket(7, self.project_id, "first-login")
        for user_id, project_id, session_key in (
            (8, self.project_id, "first-login"), (7, UUID(int=2), "first-login"),
            (7, self.project_id, "other-login"),
        ):
            with self.subTest(user=user_id, project=project_id, login=session_key):
                self.assertFalse(claim_ticket(ticket, user_id, project_id, session_key))

        self.assertTrue(claim_ticket(ticket, 7, self.project_id, "first-login"))
        self.assertFalse(claim_ticket(ticket, 7, self.project_id, "first-login"))

    def test_expired_and_malformed_tickets_are_rejected(self):
        with patch("time.time", return_value=1000):
            ticket = issue_ticket(7, self.project_id, "first-login")
        with patch("time.time", return_value=1000 + TICKET_LIFETIME + 1):
            self.assertFalse(claim_ticket(ticket, 7, self.project_id, "first-login"))
        self.assertFalse(claim_ticket("malformed", 7, self.project_id, "first-login"))
