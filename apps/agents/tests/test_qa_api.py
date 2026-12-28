import json
from hashlib import sha256
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.tests.factories import create_verified_user
from apps.agents import services
from apps.files.storage import Workspace

from .test_agent_loop import MODEL, AgentTestCase, actions, collect_events

SPEC_PATH = "tests/employee.spec.ts"
SPEC_CONTENT = "import { test } from '@playwright/test';\n"


def qa_result(*workflows):
    return "EQA_QA_RESULT\n" + json.dumps({"workflows": workflows})


class QAAgentAPITests(AgentTestCase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_login(self.owner)

    def url(self, action, *args):
        return reverse(f"projects_api:assistant:{action}", args=[self.project.pk, self.session["id"], *args])

    def generate_request(self, *, client=None, intent="qa_generate"):
        data = {"provider": "openai", "model": MODEL, "message": "Cover employee creation"}
        if intent is not None:
            data["intent"] = intent
        return (client if client is not None else self.client).post(self.url("generate"), data, format="json")

    def review(self, proposal, decision="apply"):
        return self.client.post(self.url("proposal", proposal["id"]), {"decision": decision}, format="json")

    def draft(self):
        self.script(
            actions({"tool": "read_file", "path": "employees/views.py"}),
            actions(
                {"tool": "unavailable"},
                {"tool": "write_file", "path": "employees/new.py", "content": "forbidden"},
                {"tool": "write_file", "path": "package.json", "content": "{}"},
                {"tool": "write_file", "path": SPEC_PATH, "content": SPEC_CONTENT},
            ),
            qa_result({"workflow": "Employee creation", "status": "proposed", "path": SPEC_PATH}),
        )
        response = self.generate_request()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/x-ndjson; charset=utf-8")
        events = async_to_sync(collect_events)(response.streaming_content)
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(sum("error" in row for row in events if row["type"] == "tool"), 3)
        turn = self.saved()["turns"][-1]
        self.assertEqual(turn["intent"], "qa_generate")
        self.assertEqual(len(turn["skill_revision"]), 64)
        self.assertEqual(turn["coverage"][0]["path"], SPEC_PATH)
        self.assertFalse((self.workspace / "employees" / "new.py").exists())
        self.assertEqual(len(turn["proposals"]), 1)
        self.assertEqual(turn["proposals"][0]["status"], "pending")
        self.assertFalse((self.workspace / SPEC_PATH).exists())
        return turn["proposals"][0]

    def test_review_applies_once_and_records_the_saved_revision(self):
        proposal = self.draft()
        response = self.review(proposal)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "applied")
        self.assertEqual(response.json()["applied_revision"], sha256(SPEC_CONTENT.encode()).hexdigest())
        self.assertEqual((self.workspace / SPEC_PATH).read_text(encoding="utf-8"), SPEC_CONTENT)
        with patch.object(Workspace, "create_text", side_effect=AssertionError("Duplicate file write")):
            self.assertEqual(self.review(proposal).json(), response.json())

    def test_reject_leaves_the_workspace_untouched(self):
        proposal = self.draft()
        self.assertEqual(self.review(proposal, "reject").json()["status"], "rejected")
        self.assertEqual(self.review(proposal).json()["status"], "rejected")
        self.assertFalse((self.workspace / SPEC_PATH).exists())

    def test_apply_checks_evidence_and_destination_revisions(self):
        proposal = self.draft()
        self.source.write_text("# Edited employee rules\n", encoding="utf-8")
        self.assertEqual(self.review(proposal).status_code, 409)
        self.assertFalse((self.workspace / SPEC_PATH).exists())
        self.source.write_text("# Employee creation form\n", encoding="utf-8")
        (self.workspace / SPEC_PATH).write_text(SPEC_CONTENT, encoding="utf-8")
        self.assertEqual(self.review(proposal).status_code, 409)

    def test_edit_draft_preserves_newer_saved_spec(self):
        spec = self.workspace / SPEC_PATH
        spec.write_text("// Original spec", encoding="utf-8")
        self.script(
            actions({"tool": "read_file", "path": SPEC_PATH}),
            actions({"tool": "edit_file", "path": SPEC_PATH, "old_text": "Original spec", "new_text": "Draft spec"}),
            qa_result({"workflow": "Employee creation", "status": "proposed", "path": SPEC_PATH}),
        )
        self.assertEqual(self.generate(intent="qa_generate")[-1]["type"], "complete")
        proposal = self.saved()["turns"][0]["proposals"][0]
        self.assertEqual(spec.read_text(encoding="utf-8"), "// Original spec")
        spec.write_text("// Newer saved spec", encoding="utf-8")
        self.assertEqual(self.review(proposal).status_code, 409)
        self.assertEqual(spec.read_text(encoding="utf-8"), "// Newer saved spec")

    def test_review_rechecks_the_saved_qa_path(self):
        proposal = self.draft()
        history = self.saved()
        history["turns"][0]["proposals"][0]["path"] = "utils/shared.ts"
        services.store_conversation(services.history_root(self.project), history)
        self.assertEqual(self.review(proposal).status_code, 400)
        self.assertFalse((self.workspace / "utils" / "shared.ts").exists())

    def test_write_already_completed_when_history_save_failed_is_recovered(self):
        proposal = self.draft()
        real_store = services.store_conversation

        def fail_after_write(root, history):
            if (self.workspace / SPEC_PATH).exists():
                raise OSError("Synthetic history failure")
            return real_store(root, history)

        with patch.object(services, "store_conversation", side_effect=fail_after_write):
            self.assertEqual(self.review(proposal).status_code, 503)
        self.assertTrue((self.workspace / SPEC_PATH).exists())
        with patch.object(Workspace, "create_text", side_effect=AssertionError("Duplicate file write")):
            self.assertEqual(self.review(proposal).json()["status"], "applied")

    def test_legacy_chat_still_applies_changes(self):
        self.script(actions({"tool": "write_file", "path": "employees/notes.md", "content": "Notes"}), "Done.")
        response = self.generate_request(intent=None)
        self.assertEqual(async_to_sync(collect_events)(response.streaming_content)[-1]["type"], "complete")
        self.assertEqual((self.workspace / "employees" / "notes.md").read_text(encoding="utf-8"), "Notes")
        self.assertNotIn("intent", self.saved()["turns"][0])

    def test_missing_folder_is_reported_before_provider_access(self):
        (self.workspace / "tests").rmdir()
        response = self.generate_request()
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Create a tests folder in Explorer", status_code=400)
        self.provider.assert_not_called()
        self.credential.assert_not_called()

    def test_disabled_skill_blocks_qa_before_provider_access(self):
        with patch.object(services, "skill_source", return_value=""):
            response = self.generate_request()
        self.assertContains(response, "Enable the Playwright skill", status_code=503)
        self.provider.assert_not_called()

    def test_prose_cannot_claim_a_successful_write_or_run(self):
        self.script("All tests are saved and passed.")
        events = self.generate(intent="qa_generate")
        self.assertEqual(events[-1]["type"], "complete")
        turn = self.saved()["turns"][0]
        self.assertEqual(turn["proposals"], [])
        self.assertEqual(turn["coverage"], [])
        self.assertIn("No QA changes were proposed", turn["summary"])
        self.assertNotIn("passed", turn["summary"])

    def test_url_context_omits_path_query_and_fragment_and_preserves_gaps(self):
        self.project.target.url = "https://example.test/private/path?key=opaque#fragment"
        self.project.target.save(update_fields=["url"])
        (self.workspace / "package.json").write_text('{"scripts": {}}', encoding="utf-8")
        self.script(qa_result({"workflow": "Login", "status": "gap", "detail": "Provide approved UI evidence."}))
        events = self.generate(intent="qa_generate")
        self.assertEqual(events[-1]["type"], "complete")
        self.assertEqual(self.requests[0]["qa"]["target_origin"], "https://example.test")
        self.assertEqual(self.requests[0]["qa"]["qa_script"], "missing")
        self.assertEqual(self.saved()["turns"][0]["coverage"][0]["status"], "gap")
        self.assertEqual(self.saved()["turns"][0]["proposals"], [])

    def test_existing_coverage_requires_an_excerpt_from_a_read_spec(self):
        excerpt = "expect(addedEmployee).toBeVisible()"
        (self.workspace / SPEC_PATH).write_text(excerpt, encoding="utf-8")
        self.script(actions({"tool": "read_file", "path": SPEC_PATH}), qa_result(
            {"workflow": "Employee creation", "status": "existing", "path": SPEC_PATH, "excerpt": excerpt},
            {"workflow": "Sign in", "status": "existing", "path": SPEC_PATH, "excerpt": "unobserved assertion"},
        ))
        self.assertEqual(self.generate(intent="qa_generate")[-1]["type"], "complete")
        self.assertEqual([row["status"] for row in self.saved()["turns"][0]["coverage"]], ["existing", "gap"])

    def test_cross_owner_and_missing_csrf_are_denied_before_provider_access(self):
        other = APIClient()
        other.force_login(create_verified_user("other@example.test"))
        csrf = APIClient(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(self.generate_request(client=other).status_code, 404)
        self.assertEqual(self.generate_request(client=csrf).status_code, 403)
        self.assertEqual(self.generate_request(intent="invalid").status_code, 400)
        self.provider.assert_not_called()
        self.credential.assert_not_called()
