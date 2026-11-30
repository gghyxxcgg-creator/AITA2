import json
import tempfile
import unittest
from pathlib import Path

import footage_engine as engine


class FootageEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.old_root = engine.ROOT
        self.old_library = engine.LIBRARY_FILE
        self.old_cache = engine.CACHE_DIR
        engine.ROOT = self.root
        engine.LIBRARY_FILE = self.root / "footage_library.json"
        engine.CACHE_DIR = self.root / ".cache"
        self.old_commons = engine._commons_candidates
        engine._commons_candidates = lambda category: None
        self.clip = self.root / "creator_clip.mp4"
        self.clip.write_bytes(b"test-video")

    def tearDown(self):
        engine.ROOT = self.old_root
        engine.LIBRARY_FILE = self.old_library
        engine.CACHE_DIR = self.old_cache
        engine._commons_candidates = self.old_commons
        self.temp.cleanup()

    def write_registry(self, permission=True, categories=None):
        engine.LIBRARY_FILE.write_text(json.dumps({"version": 1, "clips": [{
            "clip_id": "creator-clip-1", "creator": "Test Creator",
            "rights_holder": "Test Creator", "source_url": "https://example.com/post",
            "local_path": "creator_clip.mp4", "permission_granted": permission,
            "permission_reference": "permission-record-123", "license": "written grant",
            "permitted_platforms": ["tiktok"], "categories": categories or ["general"],
            "tags": ["ambient", "asmr"], "usage_count": 0
        }]}), encoding="utf-8")

    def test_selects_explicitly_permissioned_local_clip(self):
        self.write_registry()
        path, metadata = engine.choose_background("A roommate conflict story")
        self.assertEqual(path, self.clip)
        self.assertEqual(metadata["selection_status"], "permission_verified_registry")

    def test_rejects_clip_without_permission(self):
        self.write_registry(permission=False)
        path, metadata = engine.choose_background("A roommate conflict story")
        self.assertIsNone(path)
        self.assertEqual(metadata["selection_status"], "no_approved_footage")

    def test_commercial_derivative_licenses_only(self):
        self.assertTrue(engine._commercial_derivative_license("CC BY 4.0"))
        self.assertTrue(engine._commercial_derivative_license("CC BY-SA 3.0"))
        self.assertTrue(engine._commercial_derivative_license("CC0"))
        self.assertFalse(engine._commercial_derivative_license("CC BY-NC 4.0"))
        self.assertFalse(engine._commercial_derivative_license("CC BY-ND 4.0"))
        self.assertFalse(engine._commercial_derivative_license("Unknown"))

    def test_rejects_legacy_minecraft_tagged_clip(self):
        self.write_registry()
        data = json.loads(engine.LIBRARY_FILE.read_text())
        data["clips"][0]["tags"] = ["minecraft", "gameplay"]
        engine.LIBRARY_FILE.write_text(json.dumps(data))
        path, metadata = engine.choose_background("A story")
        self.assertIsNone(path)
        self.assertEqual(metadata["selection_status"], "no_approved_footage")

    def test_legacy_fallback_remains_available(self):
        self.write_registry(permission=False)
        path, metadata = engine.choose_background("A story", self.clip)
        self.assertEqual(path, self.clip)
        self.assertEqual(metadata["selection_status"], "legacy_fallback")


if __name__ == "__main__":
    unittest.main()
