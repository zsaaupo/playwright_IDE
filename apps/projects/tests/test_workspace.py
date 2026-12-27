from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import create_verified_user

from .factories import make_project


class ProjectWorkspaceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_verified_user()
        cls.other = create_verified_user("other@example.com")
        cls.project = make_project(cls.owner)

    def test_owner_can_open_workspace_with_file_routes_and_monaco_assets(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("projects:workspace", args=[self.project.pk]))

        self.assertContains(response, self.project.name)
        self.assertContains(response, 'aria-label="Open files"')
        self.assertContains(response, "vendor/monaco/workspace-files.js")
        self.assertContains(response, reverse("projects_api:workspace_files:editor-context", args=[self.project.pk]))
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_non_owner_gets_not_found_and_anonymous_user_goes_to_login(self):
        url = reverse("projects:workspace", args=[self.project.pk])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.logout()
        self.assertRedirects(
            self.client.get(url), f"{reverse('accounts:login')}?next={url}", fetch_redirect_response=False,
        )

    def test_dashboard_open_action_reaches_workspace_and_updates_recency(self):
        self.client.force_login(self.owner)
        opened_at = self.project.last_opened_at
        response = self.client.post(reverse("projects:open", args=[self.project.pk]), {"destination": "workspace"})

        self.assertRedirects(response, reverse("projects:workspace", args=[self.project.pk]))
        self.project.refresh_from_db()
        self.assertGreaterEqual(self.project.last_opened_at, opened_at)
