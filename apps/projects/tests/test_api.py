from unittest.mock import patch

from django.conf import settings
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from apps.accounts.tests.factories import create_verified_user
from apps.projects.models import Project
from apps.projects.view_api import ProjectPagination

from .factories import make_project


def project_api_url(action, project=None):
    kwargs = {"project_id": project.pk} if project else None
    return reverse(f"projects_api:{action}", kwargs=kwargs)


class ProjectAPITests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_verified_user()
        cls.other = create_verified_user("other@example.com")
        cls.project = make_project(cls.owner)
        cls.private_project = make_project(cls.other, "Private project")

    def setUp(self):
        self.client.force_login(self.owner)

    def test_lists_and_paginates_only_the_signed_in_owners_projects(self):
        other_owned_project = make_project(self.owner, "Account QA")

        with patch.object(ProjectPagination, "page_size", 1):
            first = self.client.get(project_api_url("list"))
            second = self.client.get(project_api_url("list"), {"page": 2})

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["count"], 2)
        self.assertIsNotNone(first.json()["next"])
        included_ids = {page.json()["results"][0]["id"] for page in (first, second)}
        self.assertEqual(included_ids, {str(self.project.pk), str(other_owned_project.pk)})

    def test_create_and_retrieve_with_false_and_zero_settings(self):
        response = self.client.post(
            project_api_url("list"),
            {
                "name": "Search QA",
                "target_url": "https://search.example.test",
                "settings": {"browser": "webkit", "headless": False, "retries": 0},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 201)
        project = Project.objects.get(pk=response.json()["id"])
        self.assertEqual(project.owner, self.owner)
        detail = self.client.get(project_api_url("detail", project))
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()["revision"], 1)
        self.assertEqual(detail.json()["settings"]["browser"], "webkit")
        self.assertFalse(detail.json()["settings"]["headless"])
        self.assertEqual(detail.json()["settings"]["retries"], 0)
        self.assertNotIn("owner", detail.json())

    def test_invalid_target_and_settings_return_field_errors_without_creating_project(self):
        response = self.client.post(
            project_api_url("list"),
            {
                "name": "Invalid QA",
                "target_url": "https://qa:secret@example.test",
                "settings": {"workers": 0, "browser": "unknown", "timeout_ms": 0},
            },
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        fields = response.json()["error"]["fields"]
        self.assertIn("target_url", fields)
        self.assertEqual(set(fields["settings"]), {"workers", "browser", "timeout_ms"})
        self.assertFalse(Project.objects.filter(name="Invalid QA").exists())

    def test_patch_preserves_omitted_settings_and_returns_conflict_for_stale_revision(self):
        url = project_api_url("detail", self.project)
        saved = self.client.patch(url, {"revision": 1, "settings": {"workers": 3}}, format="json")

        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["revision"], 2)
        self.assertEqual(saved.json()["settings"]["workers"], 3)
        self.assertEqual(saved.json()["settings"]["browser"], "chromium")
        self.assertTrue(saved.json()["settings"]["headless"])

        stale = self.client.patch(url, {"revision": 1, "name": "Stale name"}, format="json")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["error"]["code"], "project_revision_conflict")
        self.assertEqual(self.client.get(url).json()["name"], "Checkout QA")

    def test_open_updates_recency_and_delete_removes_access(self):
        Project.objects.filter(pk=self.project.pk).update(last_opened_at=None)

        opened = self.client.post(project_api_url("open", self.project), {}, format="json")

        self.assertEqual(opened.status_code, 200)
        self.assertIsNotNone(opened.json()["last_opened_at"])
        self.assertEqual(opened.json()["revision"], 1)
        detail = project_api_url("detail", self.project)
        self.assertEqual(self.client.delete(detail).status_code, 204)
        self.assertEqual(self.client.get(detail).status_code, 404)

    def test_other_owners_get_not_found_for_all_project_actions(self):
        detail = project_api_url("detail", self.private_project)
        endpoints = (
            ("get", detail, {}),
            ("patch", detail, {"data": {"name": "Unauthorized"}, "format": "json"}),
            ("post", project_api_url("open", self.private_project), {}),
            ("delete", detail, {}),
        )

        for method, url, kwargs in endpoints:
            with self.subTest(method=method):
                self.assertEqual(getattr(self.client, method)(url, **kwargs).status_code, 404)

        self.private_project.refresh_from_db()
        self.assertEqual(self.private_project.name, "Private project")
        self.assertEqual(self.private_project.revision, 1)

    def test_anonymous_users_cannot_read_or_create_projects(self):
        client = APIClient()

        self.assertEqual(client.get(project_api_url("list")).status_code, 403)
        self.assertEqual(client.post(project_api_url("list"), {}, format="json").status_code, 403)

    def test_session_authenticated_patch_requires_csrf(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        url = project_api_url("detail", self.project)
        values = {"name": "Protected update"}

        self.assertEqual(client.patch(url, values, format="json").status_code, 403)

        client.get(reverse("accounts:login"))
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.patch(url, values, format="json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["name"], "Protected update")
