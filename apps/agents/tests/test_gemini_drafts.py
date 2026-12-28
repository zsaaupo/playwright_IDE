import json

from django.test import SimpleTestCase

from apps.agents.providers import ProviderProblem
from apps.agents.views import parse_actions
from apps.agents.workspace_tools import ACTION_PREFIX, MAX_CALLS_PER_ROUND


class GeminiDraftParsingTests(SimpleTestCase):
    def test_only_first_complete_batch_is_used_for_qa(self):
        reads = [{"tool": "read_file", "path": "README.md"}]
        first = ACTION_PREFIX + json.dumps(reads)
        for tail in ("\nDone", "\r\nEQA_ACTIONS\n[{\"tool\":\"write_file\"}]", "\n[]"):
            with self.subTest(tail=tail):
                self.assertEqual(parse_actions(first + tail, gemini_qa=True), reads)
                with self.assertRaises(ProviderProblem):
                    parse_actions(first + tail)

    def test_invalid_batches_remain_blocked(self):
        for payload in ("[", "[]", "{}", "[{}] junk", r'[{"content":"\q"}]',
                        json.dumps([{}] * (MAX_CALLS_PER_ROUND + 1))):
            with self.subTest(payload=payload), self.assertRaises(ProviderProblem):
                parse_actions(ACTION_PREFIX + payload, gemini_qa=True)

    def test_valid_content_is_unchanged(self):
        calls = [{"tool": "write_file", "content": "a\nb ]\nEQA_ACTIONS\n[]"}]
        for mode in (True, False):
            self.assertEqual(parse_actions(ACTION_PREFIX + json.dumps(calls), gemini_qa=mode), calls)
