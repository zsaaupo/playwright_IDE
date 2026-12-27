from datetime import timedelta
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.accounts.tests.factories import create_verified_user
from apps.projects import services
from apps.projects.models import Project, ProjectRevision, ProjectSettings, ProjectTarget
from apps.projects.validators import validate_website_url

from .factories import make_project


class WebsiteURLTests(SimpleTestCase):
    def test_accepts_http_https_and_local_development_targets(self):
        for url in ("https://example.test/login#form", "http://localhost:3000", "http://[::1]:8000/"):
            with self.subTest(url=url):
                validate_website_url(url)

    def test_rejects_invalid_schemes_and_urls_with_credentials(self):
        urls = ("ftp://example.test", "javascript:alert(1)", "https://qa:password@example.test", "not a URL")
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValidationError):
                validate_website_url(url)


class ProjectServiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_verified_user()
        cls.other = create_verified_user("another@example.com")
        cls.project = make_project(cls.owner)

    def test_create_initializes_target_settings_and_revision(self):
        project = self.project
        snapshot = project.revisions.get(number=1).configuration

        self.assertEqual(project.owner, self.owner)
        self.assertEqual(project.revision, 1)
        self.assertIsNotNone(project.last_opened_at)
        self.assertEqual(snapshot["target_url"], project.target.url)
        self.assertEqual(snapshot["settings"]["browser"], ProjectSettings.Browser.CHROMIUM)
        self.assertTrue(snapshot["settings"]["headless"])
        self.assertEqual(snapshot["settings"]["retries"], 0)

    def test_update_records_configuration_without_modifying_the_earlier_revision(self):
        project = services.update_project(
            self.owner,
            self.project.pk,
            project_data={"name": "Renamed QA"},
            target_url="https://account.example.test",
            settings_data={"headless": False, "browser": "firefox", "retries": 0},
            expected_revision=1,
        )
        first = project.revisions.get(number=1).configuration
        second = project.revisions.get(number=2).configuration

        self.assertEqual(project.revision, 2)
        self.assertEqual(first["name"], "Checkout QA")
        self.assertEqual(first["target_url"], "https://shop.example.test")
        self.assertTrue(first["settings"]["headless"])
        self.assertEqual(second["name"], "Renamed QA")
        self.assertEqual(second["target_url"], "https://account.example.test")
        self.assertEqual(second["settings"]["browser"], "firefox")
        self.assertFalse(second["settings"]["headless"])
        self.assertEqual(second["settings"]["retries"], 0)
        self.assertEqual(second["settings"]["workers"], first["settings"]["workers"])

    def test_saving_the_same_values_does_not_increment_the_revision(self):
        project = services.update_project(
            self.owner, self.project.pk, project_data={"name": self.project.name},
            target_url=self.project.target.url, settings_data={"workers": 1}, expected_revision=1,
        )

        self.assertEqual(project.updated_at, self.project.updated_at)
        self.assertEqual(project.revision, 1)
        self.assertEqual(project.revisions.count(), 1)

    def test_stale_save_preserves_the_latest_project(self):
        services.update_project(self.owner, self.project.pk, project_data={"name": "Latest"}, expected_revision=1)

        with self.assertRaises(services.ProjectChanged):
            services.update_project(
                self.owner, self.project.pk, project_data={"name": "Stale"},
                settings_data={"workers": 4}, expected_revision=1,
            )

        self.project.refresh_from_db()
        self.assertEqual(self.project.name, "Latest")
        self.assertEqual(self.project.revision, 2)
        self.assertEqual(self.project.settings.workers, 1)
        self.assertEqual(self.project.revisions.count(), 2)

    def test_open_only_updates_recency(self):
        opened_at = timezone.now() + timedelta(minutes=5)

        with patch("apps.projects.services.timezone.now", return_value=opened_at):
            project = services.open_project(self.owner, self.project.pk)

        self.assertEqual(project.last_opened_at, opened_at)
        self.assertEqual(project.updated_at, self.project.updated_at)
        self.assertEqual(project.revision, 1)
        self.assertEqual(project.revisions.count(), 1)

    def test_non_owner_cannot_open_update_or_delete_project(self):
        with self.assertRaises(Http404):
            services.open_project(self.other, self.project.pk)
        with self.assertRaises(Http404):
            services.update_project(self.other, self.project.pk, project_data={"name": "Unauthorized"})
        with self.assertRaises(Http404):
            services.delete_project(self.other, self.project.pk)

        self.assertEqual(Project.objects.get(pk=self.project.pk).name, "Checkout QA")

    @patch("apps.projects.services.record_revision", side_effect=RuntimeError("synthetic write failure"))
    def test_create_rolls_back_target_and_settings_if_revision_cannot_be_saved(self, record_revision):
        with self.assertRaises(RuntimeError):
            make_project(self.other, "Incomplete project")

        record_revision.assert_called_once()
        self.assertFalse(Project.objects.filter(owner=self.other).exists())
        self.assertFalse(ProjectTarget.objects.exclude(project=self.project).exists())
        self.assertFalse(ProjectSettings.objects.exclude(project=self.project).exists())

    @patch("apps.projects.services.record_revision", side_effect=RuntimeError("synthetic write failure"))
    def test_update_rolls_back_every_change_if_revision_cannot_be_saved(self, record_revision):
        with self.assertRaises(RuntimeError):
            services.update_project(
                self.owner, self.project.pk, project_data={"name": "Incomplete save"},
                target_url="https://changed.example.test", settings_data={"workers": 4},
            )

        record_revision.assert_called_once()
        saved = services.owned_project(self.owner, self.project.pk)
        self.assertEqual(saved.name, "Checkout QA")
        self.assertEqual(saved.target.url, "https://shop.example.test")
        self.assertEqual(saved.settings.workers, 1)
        self.assertEqual(saved.revision, 1)

    def test_database_constraints_reject_invalid_settings_and_duplicate_revision(self):
        for field in ("workers", "timeout_ms"):
            with self.subTest(field=field), self.assertRaises(IntegrityError), transaction.atomic():
                ProjectSettings.objects.filter(project=self.project).update(**{field: 0})
        with self.assertRaises(IntegrityError), transaction.atomic():
            ProjectRevision.objects.create(project=self.project, number=1, configuration={})

    def test_delete_removes_project_target_settings_and_revisions(self):
        project_id = self.project.pk

        services.delete_project(self.owner, project_id)

        self.assertFalse(Project.objects.filter(pk=project_id).exists())
        self.assertFalse(ProjectTarget.objects.filter(project_id=project_id).exists())
        self.assertFalse(ProjectSettings.objects.filter(project_id=project_id).exists())
        self.assertFalse(ProjectRevision.objects.filter(project_id=project_id).exists())
