"""过期热更 overlay 清理：旧热更包不能覆盖新版内置 pipeline。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent.update.resource_update import cleanup_stale_hot_overlay, hot_overlay_stale


def _manifest(version: int) -> dict:
    return {"schema_version": 1, "resource_version": version, "files": {}}


class TestStaleHotOverlay(unittest.TestCase):
    def test_older_hot_is_stale_and_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hot = root / "hot"
            data = root / "data"
            old_file = hot / "resource" / "base" / "pipeline" / "05_main.json"
            old_file.parent.mkdir(parents=True)
            old_file.write_text('{"old": true}', encoding="utf-8")
            import hashlib

            digest = hashlib.sha256(old_file.read_bytes()).hexdigest()
            state = {
                "resource_version": 2026121301,
                "files": {
                    "resource/base/pipeline/05_main.json": {
                        "sha256": digest,
                        "size": old_file.stat().st_size,
                    }
                },
            }
            (hot / "update_state.json").write_text(
                json.dumps(state), encoding="utf-8"
            )
            bundled = root / "update" / "manifest.json"
            bundled.parent.mkdir(parents=True)
            bundled.write_text(json.dumps(_manifest(202612130945)), encoding="utf-8")

            self.assertTrue(hot_overlay_stale(hot, bundled))
            self.assertTrue(cleanup_stale_hot_overlay(hot, bundled, data_root=data))
            self.assertFalse(old_file.exists())
            self.assertFalse((hot / "update_state.json").exists())

    def test_fresh_hot_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hot = root / "hot"
            new_file = hot / "resource" / "base" / "pipeline" / "05_main.json"
            new_file.parent.mkdir(parents=True)
            new_file.write_text('{"new": true}', encoding="utf-8")
            (hot / "update_state.json").write_text(
                json.dumps({"resource_version": 202612130946, "files": {}}),
                encoding="utf-8",
            )
            bundled = root / "update" / "manifest.json"
            bundled.parent.mkdir(parents=True)
            bundled.write_text(json.dumps(_manifest(202612130945)), encoding="utf-8")

            self.assertFalse(hot_overlay_stale(hot, bundled))
            self.assertFalse(cleanup_stale_hot_overlay(hot, bundled))
            self.assertTrue(new_file.exists())
            self.assertTrue((hot / "update_state.json").exists())


if __name__ == "__main__":
    unittest.main()