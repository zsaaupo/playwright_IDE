import os
import stat
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from django.test import SimpleTestCase, override_settings

from apps.files.storage import (
    Workspace,
    WorkspaceProblem,
    components,
    discard_project_workspace,
    entry_kind,
    provision_workspace,
)


class WorkspacePathTests(SimpleTestCase):
    def test_accepts_nested_paths_and_root_only_when_requested(self):
        self.assertEqual(components("tests/café.spec.ts"), ("tests", "café.spec.ts"))
        self.assertEqual(components(".env.example"), (".env.example",))
        self.assertEqual(components("", allow_root=True), ())
        with self.assertRaises(WorkspaceProblem):
            components("")

    def test_rejects_paths_outside_workspace_and_windows_aliases(self):
        names = (
            "../config.py", "tests/../config.py", "/absolute", "C:/absolute",
            "tests\\file.ts", "//server/share", "tests//file.ts", "file.ts:stream",
            "AUX.txt", "COM1.log", "trailing.", "trailing ", "bad\x00name", "file?.ts",
            ".git/config", ".AWS/credentials", "tests/.env.local", ".eqa-save-staging",
        )

        for name in names:
            with self.subTest(name=name):
                with self.assertRaises(WorkspaceProblem) as error:
                    components(name)
                self.assertEqual(error.exception.code, "invalid_path")

    def test_rejects_symlinks_junctions_and_hardlinked_files(self):
        cases = (
            SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0, st_nlink=1),
            SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_nlink=1),
            SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0, st_nlink=2),
        )
        for case in cases:
            with self.subTest(case=case):
                self.assertIsNone(entry_kind(case))


class WorkspaceStorageTests(SimpleTestCase):
    project_id = UUID(int=1)

    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.storage = directory / "storage"
        self.enterContext(override_settings(PRIVATE_STORAGE_ROOT=self.storage))
        self.root = provision_workspace(7, self.project_id)
        self.workspace = Workspace(self.root)

    def create_text(self, path, text):
        self.workspace.create(path, "file")
        empty = self.workspace.read_text(path)
        return self.workspace.save(path, text, empty["revision"])

    def test_provisions_standard_folders_and_keeps_existing_files(self):
        self.create_text("tests/user.spec.ts", "user changes")
        self.assertEqual(provision_workspace(7, self.project_id), self.root)
        listed = {entry["name"]: entry["kind"] for entry in self.workspace.list_folder("")["entries"]}

        self.assertEqual(listed["tests"], "folder")
        self.assertEqual(listed["fixtures"], "folder")
        self.assertEqual(listed["test-data"], "folder")
        self.assertEqual(listed["playwright.config.ts"], "file")
        self.assertEqual(listed["README.md"], "file")
        self.assertEqual(self.workspace.read_text("tests/user.spec.ts")["content"], "user changes")

    def test_project_cleanup_preserves_other_projects_and_owners(self):
        same_owner = provision_workspace(7, UUID(int=2))
        other_owner = provision_workspace(9, self.project_id)

        discard_project_workspace(7, self.project_id)
        discard_project_workspace(7, self.project_id)

        self.assertFalse(self.root.exists())
        self.assertTrue((same_owner / "README.md").exists())
        self.assertTrue((other_owner / "README.md").exists())

    def test_moves_and_deletes_entries_and_preserves_siblings(self):
        self.workspace.create("tests/login", "folder")
        self.create_text("tests/login/Check.ts", "export {};\n")
        self.create_text("tests/untouched.ts", "untouched")
        renamed = self.workspace.move("tests/login/Check.ts", "tests/login/check.ts")
        moved = self.workspace.move("tests/login", "pages/login")

        self.assertEqual(renamed["name"], "check.ts")
        self.assertEqual(moved["path"], "pages/login")
        self.assertEqual(self.workspace.read_text("pages/login/check.ts")["content"], "export {};\n")
        self.workspace.delete("pages/login")
        self.assertFalse((self.root / "pages/login").exists())
        self.assertEqual(self.workspace.read_text("tests/untouched.ts")["content"], "untouched")

    def test_rejects_existing_destination_and_folder_moved_into_itself(self):
        self.create_text("tests/one.ts", "one")
        self.create_text("tests/two.ts", "two")
        self.workspace.create("tests/nested", "folder")

        with self.assertRaises(FileExistsError):
            self.workspace.move("tests/one.ts", "tests/two.ts")
        with self.assertRaises(WorkspaceProblem) as error:
            self.workspace.move("tests", "tests/nested/tests")

        self.assertEqual(error.exception.code, "invalid_move")
        self.assertEqual(self.workspace.read_text("tests/one.ts")["content"], "one")
        self.assertEqual(self.workspace.read_text("tests/two.ts")["content"], "two")

    def test_atomic_save_preserves_utf8_whitespace_and_rejects_a_stale_revision(self):
        self.workspace.create("tests/login.spec.ts", "file")
        first = self.workspace.read_text("tests/login.spec.ts")
        content = "  const city = 'Dhaka — ঢাকা';\r\n"
        saved = self.workspace.save(first["path"], content, first["revision"])

        self.assertNotEqual(saved["revision"], first["revision"])
        self.assertEqual((self.root / first["path"]).read_bytes(), content.encode("utf-8"))
        with self.assertRaises(WorkspaceProblem) as error:
            self.workspace.save(first["path"], "stale", first["revision"])
        self.assertEqual(error.exception.code, "edit_conflict")
        self.assertEqual(self.workspace.read_text(first["path"])["content"], content)

    def test_failed_replacement_cleans_the_staging_file_and_keeps_old_contents(self):
        initial = self.create_text("tests/retry.spec.ts", "old contents")

        with patch.object(Path, "replace", side_effect=OSError("synthetic write failure")):
            with self.assertRaises(OSError):
                self.workspace.save(initial["path"], "new contents", initial["revision"])

        self.assertEqual(self.workspace.read_text(initial["path"])["content"], "old contents")
        self.assertEqual(list((self.root / "tests").glob(".eqa-save-*")), [])

    def test_rejects_non_text_in_editor_and_applies_limits_to_reads_and_saves(self):
        (self.root / "fixtures/raw.bin").write_bytes(b"\xff\x00")
        self.assertEqual(self.workspace.read_bytes("fixtures/raw.bin")[1], b"\xff\x00")
        with self.assertRaises(WorkspaceProblem) as error:
            self.workspace.read_text("fixtures/raw.bin")
        self.assertEqual(error.exception.code, "not_text")

        self.workspace.create("tests/small.ts", "file")
        initial = self.workspace.read_text("tests/small.ts")
        with override_settings(WORKSPACE_MAX_FILE_BYTES=8):
            limited = Workspace(self.root)
            allowed = limited.save(initial["path"], "àààà", initial["revision"])
            with self.assertRaises(WorkspaceProblem) as save_error:
                limited.save(initial["path"], "ààààà", allowed["revision"])
            (self.root / initial["path"]).write_bytes(b"123456789")
            with self.assertRaises(WorkspaceProblem) as read_error:
                limited.read_bytes(initial["path"])
        self.assertEqual(save_error.exception.status, 413)
        self.assertEqual(read_error.exception.status, 413)

    def test_protected_names_and_links_are_neither_listed_nor_opened(self):
        outside = self.storage / "outside.txt"
        outside.write_text("private", encoding="utf-8")
        (self.root / "tests/.env").write_text("private", encoding="utf-8")
        linked = self.root / "tests/linked.txt"
        try:
            os.link(outside, linked)
        except (OSError, NotImplementedError):
            self.skipTest("Temporary filesystem does not support hard links.")

        self.assertEqual(self.workspace.list_folder("tests")["entries"], [])
        with self.assertRaises(WorkspaceProblem) as error:
            self.workspace.read_text("tests/linked.txt")
        self.assertEqual(error.exception.code, "unsafe_path")
        with self.assertRaises(WorkspaceProblem):
            self.workspace.read_text("tests/.env")
        self.assertEqual(outside.read_text(encoding="utf-8"), "private")

    def test_search_matches_nested_paths_case_insensitively_and_reports_limits(self):
        self.workspace.create("tests/login", "folder")
        self.create_text("tests/login/Case.spec.ts", "export {};")

        found = self.workspace.search("LOGIN")

        self.assertIn("tests/login/Case.spec.ts", [entry["path"] for entry in found["entries"]])
        self.assertFalse(found["truncated"])
        with patch("apps.files.storage.MAX_MATCHES", 1):
            limited = self.workspace.search(".ts")
        self.assertEqual(len(limited["entries"]), 1)
        self.assertTrue(limited["truncated"])

    def test_editor_context_only_includes_supported_sources_within_budget(self):
        self.create_text("pages/login.ts", "export {};")
        self.create_text("test-data/users.json", "[]")
        self.create_text("tests/large.ts", "x" * 25)
        self.workspace.create("node_modules", "folder")
        self.create_text("node_modules/external.js", "external")
        self.workspace.create("test-results", "folder")
        self.create_text("test-results/report.json", "{}")

        with patch("apps.files.storage.MAX_EDITOR_SOURCE_BYTES", 20):
            context = self.workspace.editor_context()

        self.assertEqual(
            {file["path"]: file["content"] for file in context["files"]},
            {"pages/login.ts": "export {};", "test-data/users.json": "[]"},
        )
        self.assertTrue(context["limited"])
