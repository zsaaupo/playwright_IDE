from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from apps.accounts.tests.factories import create_verified_user
from apps.projects.tests.factories import make_project


def file_url(project, action="entries"):
    return reverse(f"projects_api:workspace_files:{action}", args=[project.pk])


class WorkspaceFileAPITests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = create_verified_user()
        cls.other = create_verified_user("another@example.com")
        cls.project = make_project(cls.owner)

    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.storage = directory / "private"
        self.enterContext(override_settings(PRIVATE_STORAGE_ROOT=self.storage))
        self.client.force_login(self.owner)

    def new_entry(self, path, kind="file"):
        return self.client.post(file_url(self.project), {"path": path, "kind": kind}, format="json")

    def read(self, path):
        return self.client.get(file_url(self.project, "content"), {"path": path})

    def test_browses_creates_moves_searches_downloads_and_deletes(self):
        listing = self.client.get(file_url(self.project))
        self.assertEqual(listing.status_code, 200)
        self.assertIn("playwright.config.ts", [entry["name"] for entry in listing.json()["entries"]])
        self.assertEqual(self.new_entry("tests/scenarios", "folder").status_code, 201)
        created = self.new_entry("tests/scenarios/Login.ts")
        self.assertEqual(created.status_code, 201)
        source = created.json()["path"]
        initial = self.read(source).json()
        body = "export const ready = true;\n"
        saved = self.client.put(
            file_url(self.project, "content"),
            {"path": source, "revision": initial["revision"], "content": body},
            format="json",
        )
        self.assertEqual(saved.status_code, 200)

        destination = "pages/Login.ts"
        moved = self.client.post(
            file_url(self.project, "move"),
            {"path": source, "destination": destination},
            format="json",
        )
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(moved.json()["path"], destination)
        found = self.client.get(file_url(self.project, "search"), {"query": "login"})
        self.assertEqual([entry["path"] for entry in found.json()["entries"]], [destination])

        downloaded = self.client.get(file_url(self.project, "download"), {"path": destination})
        self.assertEqual(downloaded.status_code, 200)
        self.assertIn("attachment", downloaded.headers["Content-Disposition"])
        self.assertEqual(b"".join(downloaded.streaming_content), body.encode())

        deleted = self.client.delete(file_url(self.project), {"path": destination}, format="json")
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self.read(destination).status_code, 404)

    def test_stale_save_returns_conflict_and_keeps_newer_content(self):
        path = "tests/edit.spec.ts"
        self.assertEqual(self.new_entry(path).status_code, 201)
        original = self.read(path).json()["revision"]
        url = file_url(self.project, "content")
        latest = self.client.put(url, {"path": path, "content": "new", "revision": original}, format="json")
        stale = self.client.put(url, {"path": path, "content": "old", "revision": original}, format="json")

        self.assertEqual(latest.status_code, 200)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["error"]["code"], "edit_conflict")
        self.assertEqual(self.read(path).json()["content"], "new")

    def test_invalid_path_and_duplicate_entry_return_standard_errors(self):
        invalid = self.new_entry("../settings.py")
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.json()["error"]["code"], "invalid_path")
        self.assertEqual(self.new_entry("tests/new.ts").status_code, 201)
        duplicate = self.new_entry("tests/new.ts")
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json()["error"]["code"], "entry_exists")

    def test_unauthorized_requests_do_not_provision_workspaces(self):
        self.client.force_login(self.other)
        requests = (
            ("get", "entries", {}),
            ("get", "content", {"path": "README.md"}),
            ("get", "download", {"path": "README.md"}),
            ("get", "editor-context", {}),
            ("get", "search", {"query": "README"}),
            ("post", "entries", {"path": "one.ts", "kind": "file"}),
            ("post", "move", {"path": "README.md", "destination": "moved.md"}),
            ("delete", "entries", {"path": "README.md"}),
        )
        for method, action, data in requests:
            with self.subTest(method=method, action=action):
                kwargs = {"format": "json"} if method != "get" else {}
                response = getattr(self.client, method)(file_url(self.project, action), data, **kwargs)
                self.assertEqual(response.status_code, 404)
        self.assertFalse(self.storage.exists())

        self.client.logout()
        self.assertEqual(self.client.get(file_url(self.project)).status_code, 403)
        self.assertFalse(self.storage.exists())

    def test_creation_requires_session_csrf_token(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.owner)
        payload = {"path": "tests/protected.ts", "kind": "file"}
        url = file_url(self.project)

        self.assertEqual(client.post(url, payload, format="json").status_code, 403)
        self.assertFalse(self.storage.exists())
        client.get(reverse("accounts:login"))
        token = client.cookies[settings.CSRF_COOKIE_NAME].value
        response = client.post(url, payload, format="json", HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 201)

    def test_context_is_owner_scoped_and_includes_project_types(self):
        path = "pages/account.ts"
        self.assertEqual(self.new_entry(path).status_code, 201)
        revision = self.read(path).json()["revision"]
        text = "export type Account = { id: string };"
        self.client.put(file_url(self.project, "content"), {"path": path, "content": text, "revision": revision}, format="json")
        url = file_url(self.project, "editor-context")

        context = self.client.get(url)
        self.assertEqual(context.status_code, 200)
        self.assertIn({"path": path, "content": text}, context.json()["files"])
        self.assertNotIn("README.md", [file["path"] for file in context.json()["files"]])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_project_delete_schedules_private_workspace_cleanup(self):
        self.assertEqual(self.new_entry("tests/delete-me.ts").status_code, 201)
        path = self.storage / "workspaces" / str(self.owner.pk) / str(self.project.pk)
        self.assertTrue(path.exists())
        workspace_present_at_shutdown = []

        def record_terminal_shutdown(_owner_id, _project_id):
            workspace_present_at_shutdown.append(path.exists())

        with patch("apps.projects.services.stop_project_terminals", side_effect=record_terminal_shutdown) as stop:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.delete(reverse("projects_api:detail", args=[self.project.pk]))
                stop.assert_not_called()
                self.assertTrue(path.exists())

        self.assertEqual(response.status_code, 204)
        stop.assert_called_once_with(self.owner.pk, self.project.pk)
        self.assertEqual(workspace_present_at_shutdown, [True])
        self.assertFalse(path.exists())
