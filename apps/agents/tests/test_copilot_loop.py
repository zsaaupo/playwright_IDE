import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from copilot.session_events import AssistantMessageData, AssistantMessageDeltaData

from apps.agents import providers
from apps.agents.workspace_tools import AgentFiles

from .test_agent_loop import AgentTestCase, actions


class CopilotLoopTests(AgentTestCase):
    def replay(self, *rounds):
        # Use the installed SDK's event types, but never launch a client or send a prompt.
        replies = iter(rounds)
        client = self.enterContext(patch("copilot.CopilotClient"))
        runtime = client.return_value.__aenter__.return_value

        async def create_session(**kwargs):
            emit = kwargs["events"]["on_event"]
            session = MagicMock()

            async def send(context, timeout):
                self.requests.append(json.loads(context))
                for index, content in enumerate(next(replies)):
                    mid = str(index)
                    for chunk in (content[:4], content[4:]):
                        emit(SimpleNamespace(data=AssistantMessageDeltaData(message_id=mid, delta_content=chunk)))
                    event = SimpleNamespace(data=AssistantMessageData(message_id=mid, content=content))
                    emit(event)
                return event

            session.__aenter__.return_value.send_and_wait = send
            return session

        runtime.create_session = create_session

        def github_stream(provider, model, instructions, context, credential):
            return providers.stream_provider("github", "auto", instructions, context, SimpleNamespace(token="offline"))

        self.provider.side_effect = github_stream
        return self.generate()

    def test_first_request_survives_progress_and_later_blocked_message(self):
        events = self.replay(
            ["Checking files.", actions({"tool": "list_files", "path": "."}),
             actions({"tool": "list_files", "path": ""}), "Blocked: no tool results."],
            [actions({"tool": "read_file", "path": "employees/views.py"})],
            ["Reviewing the file.", "Found the employee form."],
        )
        self.assertEqual([e["type"] for e in events], ["activity", "tool", "tool", "complete"])
        self.assertEqual(len(self.requests), 3)
        self.assertIn("employees/", self.requests[1]["tool_results"][0]["paths"])
        self.assertIn("Employee creation", self.requests[2]["tool_results"][1]["content"])
        self.assertNotIn("Checking files.", self.saved()["turns"][0]["summary"])
        self.assertIn("Found the employee form.", self.saved()["turns"][0]["summary"])

    def test_inline_example_is_not_a_tool_request(self):
        example = "Example only: " + actions({"tool": "list_files", "path": ""})
        events = self.replay(["Thinking.", example])
        self.assertEqual([e["type"] for e in events], ["activity", "complete"])
        self.assertIn(example, self.saved()["turns"][0]["summary"])
        self.assertNotIn("Thinking.", self.saved()["turns"][0]["summary"])

    def test_root_alias_only_for_listing(self):
        files = AgentFiles()
        for tool, path in [("read_file", "."), ("list_files", ".."), ("list_files", "../private")]:
            with self.subTest(tool=tool, path=path):
                self.assertIn("error", files.call(None, {"tool": tool, "path": path}))
