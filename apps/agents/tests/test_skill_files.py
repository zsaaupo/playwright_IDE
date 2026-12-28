import json
from base64 import b64decode
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from apps.agents import services, skill_files, views
from apps.agents.qa import QA_INTENT
from apps.agents.workspace_tools import redact

from .test_agent_loop import AgentTestCase, actions

SOURCE = services.skill_source
BUNDLE = "skills/playwright-tester/SKILL.md"


@override_settings(AI_PLAYWRIGHT_SKILL=BUNDLE)
class SkillReaderTests(SimpleTestCase):
    def test_all_packaged_files_survive_provider_serialization(self):
        files = {}
        guidance = SOURCE(files=files)
        root = (settings.BASE_DIR / BUNDLE).parent
        self.assertEqual(set(files), set(skill_files.FILES))
        prompt = {"context": {"previous_turns": []}, "skill_files": files}
        for name in files:
            with self.subTest(name=name):
                self.assertIn(name, guidance)
                offset = 0
                parts = []
                while offset is not None:
                    result = skill_files.read_skill_file(files, {"path": name, "offset": offset})
                    context = json.loads(views.provider_context(prompt, guidance, [result], False))
                    self.assertNotIn("skill_files", context)
                    page = context["tool_results"][0]
                    parts.append(page["content"])
                    offset = page["next_offset"]
                    if offset is not None:
                        self.assertGreater(offset, page["offset"])
                value = "".join(parts)
                raw = (root / name).read_bytes()
                if name.endswith(".woff2"):
                    self.assertEqual(b64decode(value, validate=True), raw)
                else:
                    self.assertEqual(value, redact(raw.decode("utf-8-sig")))

    def test_only_exact_inventory_paths_and_offsets(self):
        files = {"SKILL.md": "sample"}
        for path in ("../SKILL.md", "/SKILL.md", "other.md", None, [], r"C:\SKILL.md"):
            self.assertIn("error", skill_files.read_skill_file(files, {"path": path}))
        for offset in (-1, 6, True, "1"):
            self.assertIn("error", skill_files.read_skill_file(files, {"path": "SKILL.md", "offset": offset}))

    @override_settings(AI_PLAYWRIGHT_SKILL="")
    def test_disabled(self):
        files = {}
        self.assertEqual(SOURCE(files=files), "")
        self.assertIn("error", skill_files.read_skill_file(files, {"path": "SKILL.md"}))


@override_settings(AI_PLAYWRIGHT_SKILL=BUNDLE)
class SkillLoopTests(AgentTestCase):
    def check_loop(self, **kwargs):
        name = "references/reporting.md"
        (self.workspace / "tests").mkdir(exist_ok=True)
        (self.workspace / "references").mkdir(exist_ok=True)
        (self.workspace / name).write_text("Project copy", encoding="utf-8")
        self.script(actions({"tool": "read_skill_file", "path": name}), "Review complete.")
        with patch.object(services, "skill_source", SOURCE):
            events = self.generate(**kwargs)
        self.assertEqual(events[-1]["type"], "complete", events[-1].get("message"))
        self.assertNotIn("skill_files", self.requests[0])
        result = self.requests[1]["tool_results"][0]
        self.assertEqual(result["content"], skill_files.load_bundle()[name])
        self.assertFalse(self.saved()["turns"][-1].get("evidence"))
        self.assertEqual((self.workspace / name).read_text(), "Project copy")

    def test_chat(self):
        self.check_loop()

    def test_qa(self):
        self.check_loop(intent=QA_INTENT)
