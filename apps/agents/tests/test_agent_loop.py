import asyncio
import json
from contextlib import aclosing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from asgiref.sync import async_to_sync
from django.core.cache import cache
from django.test import SimpleTestCase, TransactionTestCase, override_settings

from apps.accounts.tests.factories import create_verified_user
from apps.agents import services, views
from apps.agents.providers import ProviderProblem
from apps.files.storage import provision_workspace
from apps.projects.tests.factories import make_project

MODEL = "offline-agent-model"


def actions(*calls):
    return "EQA_ACTIONS\n" + json.dumps(calls)


async def collect_events(stream):
    return [json.loads(line) async for line in stream]


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AgentTestCase(TransactionTestCase):
    def setUp(self):
        self.owner = create_verified_user()
        self.project = make_project(self.owner)
        temporary = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(PRIVATE_STORAGE_ROOT=Path(temporary)))
        cache.clear()
        self.addCleanup(cache.clear)
        self.requests = []
        self.credential = self.enterContext(patch.object(views, "resolve_credential", return_value="offline"))
        self.provider = self.enterContext(patch.object(views, "stream_provider"))
        self.provider.side_effect = AssertionError("No live provider calls are allowed")
        self.enterContext(patch.object(services, "available_models", return_value={"openai": [MODEL]}))
        self.enterContext(patch.object(services, "skill_source", return_value="Trusted Playwright guidance."))
        self.workspace = provision_workspace(self.owner.pk, self.project.pk)
        (self.workspace / "employees").mkdir()
        self.source = self.workspace / "employees" / "views.py"
        self.source.write_text("# Employee creation form\n", encoding="utf-8")
        self.session = services.create_conversation(self.owner, self.project.pk)

    def prompt(self, **kwargs):
        return services.prepare_prompt(
            self.owner, self.project.pk, self.session["id"],
            provider="openai", model=MODEL, message="Review employee creation", **kwargs,
        )

    def saved(self):
        return services.get_conversation(self.owner, self.project.pk, self.session["id"])

    def script(self, *replies):
        sequence = iter(replies)

        async def stream(provider, model, instructions, context, credential):
            self.requests.append(json.loads(context))
            reply = next(sequence, None)
            self.assertIsNotNone(reply, "Unexpected provider request")
            if isinstance(reply, Exception):
                raise reply
            yield "delta", reply[:4]
            yield "delta", reply[4:]
            yield "usage", {"input_tokens": 20, "output_tokens": 5}

        self.provider.side_effect = stream

    def generate(self, **kwargs):
        return async_to_sync(collect_events)(
            views.generate_events(self.owner, self.project.pk, self.session["id"], self.prompt(**kwargs)),
        )


class AgentLoopTests(AgentTestCase):
    def test_direct_answer_saves_one_turn(self):
        self.script("Employee creation requires a form.")
        events = self.generate()
        self.assertEqual([row["type"] for row in events], ["activity", "complete"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(self.saved()["turns"]), 1)
        self.assertEqual(self.saved()["turns"][0]["proposals"], [])

    def test_list_read_and_answer(self):
        self.script(
            actions({"tool": "list_files", "path": ""}),
            actions({"tool": "read_file", "path": "employees/views.py"}),
            "The saved view describes employee creation.",
        )
        events = self.generate()
        self.assertEqual([row["type"] for row in events], ["activity", "tool", "tool", "complete"])
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.requests[0]["tool_results"], [])
        self.assertIn("employees/", self.requests[1]["tool_results"][0]["paths"])
        self.assertIn("Employee creation", self.requests[2]["tool_results"][1]["content"])
        self.assertEqual(len(self.saved()["turns"]), 1)
        self.assertEqual(self.saved()["turns"][0]["usage"]["input_tokens"], 60)
        self.assertEqual(self.saved()["turns"][0]["usage"]["output_tokens"], 15)

    def test_batched_actions_keep_order(self):
        self.script(actions(
            {"tool": "list_files", "path": "employees"},
            {"tool": "read_file", "path": "employees/views.py"},
        ), "Done.")
        self.assertEqual([row["type"] for row in self.generate()], ["activity", "tool", "tool", "complete"])
        self.assertEqual([row["tool"] for row in self.requests[1]["tool_results"]], ["list_files", "read_file"])

    def test_malformed_reply_releases_lease(self):
        for reply in ("EQA_ACTIONS\n{", "EQA_ACTIONS\n[]", "EQA_ACTIONS broken"):
            with self.subTest(reply=reply):
                self.script(reply)
                events = self.generate()
                self.assertEqual([row["type"] for row in events], ["activity", "error"])
                self.assertEqual(self.saved()["turns"], [])
        self.assertEqual(len(self.requests), 3)

    def test_provider_failure_has_no_saved_turn(self):
        self.script(ProviderProblem("Offline provider failure."))
        self.assertEqual(self.generate()[-1]["message"], "Offline provider failure.")
        self.assertEqual(self.saved()["turns"], [])

    def test_final_round_rejects_actions(self):
        self.script(*(actions({"tool": "list_files", "path": ""}) for _ in range(2)))
        with patch.object(views, "MAX_ROUNDS", 1):
            events = self.generate()
        self.assertEqual([row["type"] for row in events], ["activity", "tool", "error"])
        self.assertFalse(self.requests[-1]["tool_calls_available"])
        self.assertEqual(self.saved()["turns"], [])

    def test_close_stops_provider_and_releases_lease(self):
        closed = []

        async def stream(*args):
            try:
                yield "activity", "Waiting"
                await asyncio.Event().wait()
            finally:
                closed.append(True)

        async def close(prompt):
            response = views.AgentStreamResponse(views.generate_events(self.owner, self.project.pk, self.session["id"], prompt))
            async with aclosing(aiter(response)) as events:
                await anext(events)
                self.assertEqual(json.loads(await anext(events))["message"], "Waiting")

        self.provider.side_effect = stream
        async_to_sync(close)(self.prompt())
        self.assertEqual(closed, [True])
        self.assertEqual(self.saved()["turns"], [])
        self.script("Another turn is available.")
        self.assertEqual(self.generate()[-1]["type"], "complete")

    def test_concurrent_request_gets_busy_without_calling_provider(self):
        async def overlap(prompt, competing):
            async with aclosing(views.generate_events(self.owner, self.project.pk, self.session["id"], prompt)) as first:
                await anext(first)
                return await collect_events(views.generate_events(self.owner, self.project.pk, self.session["id"], competing))

        events = async_to_sync(overlap)(self.prompt(), self.prompt())
        self.assertEqual([row["type"] for row in events], ["error"])
        self.assertIn("already being generated", events[0]["message"])
        self.provider.assert_not_called()

    def test_identical_failing_batch_stops_and_correction_is_allowed(self):
        missing = actions({"tool": "read_file", "path": "employees/missing.py"})
        self.script(missing, missing)
        self.assertIn("without progress", self.generate()[-1]["message"])
        self.assertEqual(len(self.requests), 2)
        self.script(missing, actions({"tool": "read_file", "path": "employees/views.py"}), "Found the view.")
        self.assertEqual(self.generate()[-1]["type"], "complete")

    def test_usage_is_partial_when_a_round_omits_it(self):
        async def stream(provider, model, instructions, context, credential):
            if not json.loads(context)["tool_results"]:
                yield "delta", actions({"tool": "list_files", "path": ""})
                yield "usage", {"input_tokens": 20, "output_tokens": 5}
            else:
                yield "delta", "Done."

        self.provider.side_effect = stream
        self.assertEqual(self.generate()[-1]["type"], "complete")
        self.assertEqual(self.saved()["turns"][0]["usage"], {"input_tokens": 20, "output_tokens": 5, "status": "partial"})


class ProviderContextTests(SimpleTestCase):
    def test_serialized_budget_keeps_latest_result_and_removes_old_metadata(self):
        history = []
        latest = {"tool": "read_file", "content": "Recent evidence"}
        views.remember_results(history, [{"error": "界" * views.MAX_TOOL_OUTPUT}, latest])
        self.assertEqual(history[-1], latest)
        self.assertIn("omitted", history[0])
        self.assertLessEqual(len(json.dumps(history, ensure_ascii=True)), views.MAX_TOOL_OUTPUT)
        prompt = {"context": {"request": "Read the feature", "previous_turns": [{"reply": "界" * 300}]}}
        with patch.object(views, "MAX_PROVIDER_INPUT", 550):
            context = views.provider_context(prompt, "é" * 20, history, False)
        self.assertLessEqual(len(json.dumps(context)) + len(json.dumps("é" * 20)), 550)
        self.assertEqual(json.loads(context)["previous_turns"], [])
        self.assertEqual(json.loads(context)["tool_results"][-1], latest)
