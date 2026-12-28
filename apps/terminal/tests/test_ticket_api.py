from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from apps.accounts.tests.factories import create_verified_user
from apps.projects.tests.factories import make_project
from apps.terminal.access import claim_ticket

from .test_access import ORIGIN


@override_settings(
    DEBUG=True, TERMINAL_ENABLED=True, TERMINAL_ORIGIN=ORIGIN, ALLOWED_HOSTS=["127.0.0.1"],
    AI_ENCRYPTION_KEY="", TERMINAL_OWNER_ID="",
)
class TerminalTicketAPITests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.first = create_verified_user()
        cls.second = create_verified_user("second@example.com")
        cls.first_project = make_project(cls.first)
        cls.second_project = make_project(cls.second)

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.enterContext(patch("apps.terminal.access.os", SimpleNamespace(name="nt")))
        self.enterContext(patch(
            "apps.terminal.access.ctypes.windll",
            SimpleNamespace(shell32=SimpleNamespace(IsUserAnAdmin=Mock(return_value=0))),
            create=True,
        ))

    def post_ticket(self, client, project, **headers):
        return client.post(
            reverse("projects_api:terminal-ticket", args=[project.pk]),
            {}, format="json", HTTP_HOST="127.0.0.1:8000", **headers,
        )

    def test_each_verified_owner_can_get_a_ticket_for_their_own_project(self):
        for account, project in ((self.first, self.first_project), (self.second, self.second_project)):
            with self.subTest(account=account.email):
                self.client.force_login(account)
                response = self.post_ticket(self.client, project)

                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response.headers["Cache-Control"])
                ticket = response.json()["ticket"]
                self.assertTrue(claim_ticket(ticket, account.pk, project.pk, self.client.session.session_key))
                self.client.logout()

    def test_rejects_anonymous_cross_owner_remote_and_forwarded_requests(self):
        self.assertEqual(self.post_ticket(self.client, self.first_project).status_code, 403)
        self.client.force_login(self.second)
        self.assertEqual(self.post_ticket(self.client, self.first_project).status_code, 404)
        self.assertEqual(self.post_ticket(self.client, self.second_project, REMOTE_ADDR="192.0.2.8").status_code, 403)
        self.assertEqual(self.post_ticket(self.client, self.second_project, HTTP_X_REAL_IP="127.0.0.1").status_code, 403)

    def test_ticket_post_requires_csrf(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.first)
        self.assertEqual(self.post_ticket(client, self.first_project).status_code, 403)

        client.get(reverse("accounts:login"), HTTP_HOST="127.0.0.1:8000")
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = self.post_ticket(client, self.first_project, HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 200)

    def test_logout_revokes_only_the_current_login_terminals(self):
        self.client.force_login(self.first)
        login_key = self.client.session.session_key

        with patch("apps.terminal.sessions.stop_login_terminals") as stop:
            response = self.client.post(reverse("accounts_api:logout"), HTTP_HOST="127.0.0.1:8000")

        self.assertEqual(response.status_code, 204)
        stop.assert_called_once_with(self.first.pk, login_key)
