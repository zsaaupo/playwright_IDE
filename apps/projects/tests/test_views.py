from django.test import TestCase
from django.urls import reverse

from apps.accounts.tests.factories import create_verified_user
from apps.projects.models import Project

from .factories import make_project


def project_url(action, project=None):
    kwargs = {"project_id": project.pk} if project else None
    return reverse(f"projects:{action}", kwargs=kwargs)


def editor_data(**overrides):
    values = {
        "name": "Browser project",
        "description": "A test project",
        "target_url": "https://browser.example.test",
        "settings-browser": "firefox",
        "settings-workers": "2",
        "settings-retries": "0",
        "settings-timeout_ms": "15000",
        "settings-screenshot": "only-on-failure",
        "settings-video": "off",
        "settings-trace": "retain-on-failure",
    }
    return values | overrides


class ProjectScreenTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_verified_user()
        cls.other = create_verified_user("other@example.com")

    def setUp(self):
        self.client.force_login(self.owner)

    def test_empty_dashboard_and_create_project_using_forms(self):
        self.assertContains(self.client.get(project_url("dashboard")), "No projects yet")
        self.assertContains(self.client.get(project_url("create")), "Website URL")

        created = self.client.post(project_url("create"), editor_data())
        project = Project.objects.get(owner=self.owner)
        self.assertRedirects(created, project_url("detail", project))
        detail = self.client.get(project_url("detail", project))
        self.assertContains(detail, "Browser project")
        self.assertContains(detail, "Firefox")
        self.assertContains(detail, "Headed")
        self.assertEqual(project.settings.retries, 0)

    def test_invalid_create_shows_errors_for_both_forms(self):
        values = editor_data(target_url="ftp://example.test", **{"settings-workers": "0"})
        response = self.client.post(project_url("create"), values)

        self.assertEqual(response.status_code, 400)
        self.assertIn("target_url", response.context["form"].errors)
        self.assertIn("workers", response.context["settings_form"].errors)
        self.assertFalse(Project.objects.filter(owner=self.owner).exists())

    def test_open_post_is_the_action_that_updates_recent_projects(self):
        project = make_project(self.owner)
        make_project(self.other, "Other owner's project")
        Project.objects.filter(pk=project.pk).update(last_opened_at=None)

        self.assertEqual(self.client.get(project_url("detail", project)).status_code, 200)
        self.assertEqual(list(self.client.get(project_url("dashboard")).context["recent_projects"]), [])
        self.assertEqual(self.client.get(project_url("open", project)).status_code, 405)
        self.assertRedirects(self.client.post(project_url("open", project)), project_url("detail", project))

        dashboard = self.client.get(project_url("dashboard"))
        self.assertEqual(list(dashboard.context["recent_projects"]), [project])
        self.assertNotContains(dashboard, "Other owner's project")

    def test_rename_and_edit_settings_then_reject_stale_form(self):
        project = make_project(self.owner)
        url = project_url("settings", project)
        form = self.client.get(url).context["form"]
        revision = form.initial["revision"]

        saved = self.client.post(url, editor_data(name="Updated project", revision=revision))
        self.assertRedirects(saved, project_url("detail", project))
        old_form = self.client.post(url, editor_data(name="Stale project", revision=revision))

        self.assertContains(old_form, "Another save changed this project", status_code=409)
        project.refresh_from_db()
        self.assertEqual(project.name, "Updated project")
        self.assertEqual(project.target.url, "https://browser.example.test")
        self.assertEqual(project.revision, 2)

    def test_delete_confirmation_get_preserves_project_and_post_deletes_it(self):
        project = make_project(self.owner)
        url = project_url("delete", project)

        self.assertContains(self.client.get(url), "Delete Checkout QA?")
        self.assertTrue(Project.objects.filter(pk=project.pk).exists())
        self.assertRedirects(self.client.post(url), project_url("dashboard"))
        self.assertFalse(Project.objects.filter(pk=project.pk).exists())

    def test_non_owner_cannot_view_edit_open_or_delete_project(self):
        project = make_project(self.other)
        actions = (
            ("get", "detail"), ("get", "settings"), ("post", "settings"),
            ("post", "open"), ("get", "delete"), ("post", "delete"),
        )

        for method, action in actions:
            with self.subTest(method=method, action=action):
                response = getattr(self.client, method)(project_url(action, project))
                self.assertEqual(response.status_code, 404)

        self.assertTrue(Project.objects.filter(pk=project.pk, owner=self.other).exists())

    def test_signed_out_users_are_sent_to_login(self):
        self.client.logout()
        self.assertRedirects(
            self.client.get(project_url("dashboard")),
            f"{reverse('accounts:login')}?next=/projects/",
            fetch_redirect_response=False,
        )
