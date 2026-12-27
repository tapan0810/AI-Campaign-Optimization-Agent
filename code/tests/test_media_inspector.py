from __future__ import annotations

import sys
import types as pytypes
import unittest
from pathlib import Path
from unittest.mock import patch

CODE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_DIR))

from marketing_agent.media_inspector import MediaInspector
from marketing_agent.usage import UsageLedger


class FakePart:
    @staticmethod
    def from_text(text: str):
        return text


class FakeGenAITypes:
    Part = FakePart

    @staticmethod
    def GenerateContentConfig(**kwargs):
        return kwargs


class FakeModels:
    def __init__(self):
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return pytypes.SimpleNamespace(text="Test a clearer preview-first line.")


class FakeClient:
    def __init__(self):
        self.models = FakeModels()


class FakeTemp:
    def cleanup(self):
        pass


class MediaInspectorTextOnlyTests(unittest.TestCase):
    def _fake_modules(self):
        fake_google = pytypes.ModuleType("google")
        fake_google.__path__ = []
        fake_genai = pytypes.ModuleType("google.genai")
        fake_genai.types = FakeGenAITypes
        fake_google.genai = fake_genai
        return {"google": fake_google, "google.genai": fake_genai}

    def test_copy_only_ad_is_analyzed_without_visual_claims(self):
        client = FakeClient()
        inspector = MediaInspector(Path.cwd(), client, "test-model", UsageLedger())
        ad = {"ad_id": "ad_58", "ad_copy": "Schedule a test post\nOpen on the calendar", "cta": "Schedule a test post", "media_paths": []}
        with patch.dict(sys.modules, self._fake_modules()), \
             patch.object(inspector, "_collect_visuals", return_value=([], FakeTemp())):
            result = inspector.inspect_ads([ad], "Review the opening copy", {})
        self.assertEqual(result["status"], "text_analyzed")
        self.assertEqual(result["visual_count"], 0)
        self.assertEqual(result["text_count"], 1)
        self.assertEqual(result["source_type"], "ad_catalog_copy_cta")
        self.assertIn("Schedule a test post", client.models.calls[0]["contents"])
        self.assertIn("do not infer or describe any visual", client.models.calls[0]["contents"])

    def test_empty_copy_and_no_media_remains_unavailable(self):
        inspector = MediaInspector(Path.cwd(), FakeClient(), "test-model", UsageLedger())
        ad = {"ad_id": "ad_empty", "ad_copy": "", "cta": None, "media_paths": []}
        with patch.dict(sys.modules, self._fake_modules()), \
             patch.object(inspector, "_collect_visuals", return_value=([], FakeTemp())):
            result = inspector.inspect_ads([ad], "Review", {})
        self.assertEqual(result["status"], "no_readable_media")
        self.assertEqual(result["text_count"], 0)


if __name__ == "__main__":
    unittest.main()
