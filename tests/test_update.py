"""资源/数据热更清单、校验、应用与失败回滚。"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent.update import ManifestError, ResourceUpdater, parse_manifest


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


class TestParseManifest(unittest.TestCase):
    def test_relative_urls_and_sha(self) -> None:
        manifest = parse_manifest(
            {
                "schema_version": 1,
                "resource_version": 2,
                "min_app_version": "0.5.0",
                "files": {
                    "resource/base/templates.json": {
                        "sha256": "a" * 64,
                        "size": 10,
                    }
                },
            },
            source_url="https://example.com/releases/manifest.json",
        )
        self.assertEqual(len(manifest.files), 1)
        self.assertEqual(
            manifest.files["resource/base/templates.json"].url,
            "https://example.com/releases/resource/base/templates.json",
        )

    def test_rejects_old_app(self) -> None:
        with self.assertRaises(ManifestError):
            parse_manifest(
                {
                    "schema_version": 1,
                    "min_app_version": "9.0.0",
                    "files": {
                        "data/index/x.json": {"sha256": "a" * 64, "size": 1}
                    },
                },
                app_version="0.5.0",
            )

    def test_rejects_path_traversal(self) -> None:
        with self.assertRaises(ManifestError):
            parse_manifest(
                {
                    "schema_version": 1,
                    "files": {
                        "resource/../../etc/passwd": {
                            "sha256": "a" * 64,
                            "size": 1,
                        }
                    },
                }
            )

    def test_rejects_bad_hash(self) -> None:
        with self.assertRaises(ManifestError):
            parse_manifest(
                {
                    "schema_version": 1,
                    "files": {"data/index/x.json": {"sha256": "abc", "size": 1}},
                }
            )

    def test_parse_rollout(self) -> None:
        manifest = parse_manifest(
            {
                "schema_version": 1,
                "channel": "stable",
                "rollout": 20,
                "rollout_salt": "cohort-a",
                "files": {"data/index/x.json": {"sha256": "a" * 64, "size": 1}},
            }
        )
        self.assertEqual(manifest.channel, "stable")
        self.assertEqual(manifest.rollout, 20)
        self.assertEqual(manifest.rollout_salt, "cohort-a")

    def test_rejects_bad_rollout(self) -> None:
        with self.assertRaises(ManifestError):
            parse_manifest(
                {
                    "schema_version": 1,
                    "rollout": 101,
                    "files": {"data/index/x.json": {"sha256": "a" * 64, "size": 1}},
                }
            )

    def test_channel_manifest_urls(self) -> None:
        from agent.update import channel_manifest_urls, manifest_sources

        stable = channel_manifest_urls("stable")
        canary = channel_manifest_urls("canary")
        self.assertTrue(stable[0].endswith("/update/stable/manifest.json"))
        self.assertTrue(canary[0].endswith("/update/canary/manifest.json"))
        self.assertIn("jsdelivr", stable[1])
        self.assertEqual(manifest_sources("canary")[:2], list(canary))


class TestApply(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.payload = b'{"templates": {}}\n'
        self.index = b'{"schema_version": 2, "servants": []}\n'
        _write(self.root / "resource" / "base" / "templates.json", self.payload)
        _write(self.root / "data" / "index" / "servant_index.json", self.index)
        self.manifest_data = {
            "schema_version": 1,
            "channel": "stable",
            "resource_version": 3,
            "min_app_version": "0.5.0",
            "files": {
                "resource/base/templates.json": {
                    "sha256": _sha(self.payload),
                    "size": len(self.payload),
                },
                "data/index/servant_index.json": {
                    "sha256": _sha(self.index),
                    "size": len(self.index),
                },
            },
        }
        self.manifest_path = self.root / "manifest.json"
        self.manifest_path.write_text(json.dumps(self.manifest_data), encoding="utf-8")
        self.manifest = parse_manifest(
            self.manifest_data,
            source_url=self.manifest_path.as_uri(),
            app_version="0.5.0",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _updater(self) -> ResourceUpdater:
        return ResourceUpdater(
            hot_root=self.root / "hot",
            data_root=self.root / "hot_data",
            app_version="0.5.0",
        )

    def test_check_apply_and_idempotent(self) -> None:
        updater = self._updater()
        plan = updater.check(self.manifest)
        self.assertTrue(plan.has_update)
        self.assertEqual(len(plan.changed), 2)
        result = updater.apply(plan)
        self.assertEqual(result.updated_files, 2)
        self.assertEqual(
            (self.root / "hot" / "resource" / "base" / "templates.json").read_bytes(),
            self.payload,
        )
        self.assertEqual(
            (self.root / "hot_data" / "index" / "servant_index.json").read_bytes(),
            self.index,
        )
        self.assertEqual(updater.check(self.manifest).changed, [])

    def test_bad_hash_keeps_old_files(self) -> None:
        updater = self._updater()
        # 目标已有旧文件；把第二个文件的 hash 改错，全部下载校验失败后不得替换。
        old = b"old-index"
        target = self.root / "hot_data" / "index" / "servant_index.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(old)
        broken = dict(self.manifest_data)
        broken["files"] = {
            "resource/base/templates.json": self.manifest_data["files"]["resource/base/templates.json"],
            "data/index/servant_index.json": {
                "sha256": "b" * 64,
                "size": len(self.index),
            },
        }
        manifest = parse_manifest(
            broken,
            source_url=self.manifest_path.as_uri(),
            app_version="0.5.0",
        )
        plan = updater.check(manifest)
        with self.assertRaises(ManifestError):
            updater.apply(plan)
        self.assertEqual(target.read_bytes(), old)
        self.assertFalse(
            (self.root / "hot" / "resource" / "base" / "templates.json").exists()
        )

    def test_state_written_after_apply(self) -> None:
        updater = self._updater()
        plan = updater.check(self.manifest)
        updater.apply(plan)
        state_path = self.root / "hot" / "update_state.json"
        self.assertTrue(state_path.is_file())
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["resource_version"], 3)

    def test_old_remote_manifest_rejected_by_bundled_baseline_and_state(self) -> None:
        """旧热更清单（如未跟上 main 的旧 canary）不得覆盖内置新资源。"""
        bundled = self.root / "bundled" / "manifest.json"
        bundled.parent.mkdir(parents=True)
        bundled.write_text(
            json.dumps({"schema_version": 1, "resource_version": 10, "files": {}}),
            encoding="utf-8",
        )
        updater = ResourceUpdater(
            hot_root=self.root / "hot",
            data_root=self.root / "hot_data",
            app_version="0.5.0",
            bundled_manifest=bundled,
        )
        plan = updater.check(self.manifest)  # 远端 resource_version=3 < 内置基线 10
        self.assertTrue(plan.eligible)
        self.assertFalse(plan.has_update)
        self.assertEqual(plan.changed, [])

        # 即使没有内置基线，本机已安装过更高版本时也不允许被旧清单降级。
        state_dir = self.root / "hot"
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "update_state.json").write_text(
            json.dumps({"resource_version": 9, "files": {}}), encoding="utf-8"
        )
        no_baseline = ResourceUpdater(
            hot_root=self.root / "hot",
            data_root=self.root / "hot_data",
            app_version="0.5.0",
        )
        self.assertFalse(no_baseline.check(self.manifest).has_update)

        # 只有严格更新版本的远端清单才会被应用。
        newer_data = dict(self.manifest_data, resource_version=11)
        newer = parse_manifest(
            newer_data, source_url=self.manifest_path.as_uri(), app_version="0.5.0"
        )
        self.assertTrue(updater.check(newer).has_update)

    def test_rollout_zero_keeps_old_version(self) -> None:
        data = dict(self.manifest_data)
        data["rollout"] = 0
        manifest = parse_manifest(data, source_url=self.manifest_path.as_uri())
        updater = self._updater()
        plan = updater.check(manifest)
        self.assertFalse(plan.eligible)
        self.assertFalse(plan.has_update)
        self.assertEqual(plan.changed, [])
        self.assertEqual(plan.rollout_bucket is not None, True)

    def test_rollout_full_is_eligible(self) -> None:
        data = dict(self.manifest_data)
        data["rollout"] = 100
        manifest = parse_manifest(data, source_url=self.manifest_path.as_uri())
        plan = self._updater().check(manifest)
        self.assertTrue(plan.eligible)
        self.assertTrue(plan.has_update)

    def test_same_device_same_bucket(self) -> None:
        data = dict(self.manifest_data)
        data["rollout"] = 50
        data["rollout_salt"] = "cohort"
        manifest = parse_manifest(data, source_url=self.manifest_path.as_uri())
        first = self._updater().check(manifest).rollout_bucket
        second = self._updater().check(manifest).rollout_bucket
        self.assertEqual(first, second)

    def test_atlas_index_installed_to_hot_data(self) -> None:
        atlas = b'{"schema_version": 1, "entries": {}}\n'
        _write(self.root / "data" / "index" / "atlas_index.json", atlas)
        data = {
            "schema_version": 1,
            "resource_version": 4,
            "min_app_version": "0.6.0",
            "files": {
                "data/index/atlas_index.json": {
                    "sha256": _sha(atlas),
                    "size": len(atlas),
                }
            },
        }
        manifest = parse_manifest(
            data,
            source_url=self.manifest_path.as_uri(),
            app_version="0.6.0",
        )
        updater = self._updater()
        result = updater.apply(updater.check(manifest))
        self.assertEqual(result.updated_files, 1)
        self.assertEqual(
            (self.root / "hot_data" / "index" / "atlas_index.json").read_bytes(),
            atlas,
        )


class TestBuildManifest(unittest.TestCase):
    def test_channel_and_rollout_written(self) -> None:
        from tools.build_update_manifest import main

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "assets" / "resource"
            data = root / "data"
            _write(assets / "base" / "templates.json", b"{}\n")
            _write(data / "index" / "servant_index.json", b'{"servants": []}\n')
            out = root / "publish" / "stable"
            with redirect_stdout(StringIO()):
                code = main(
                    [
                        "--assets",
                        str(assets),
                        "--data",
                        str(data),
                        "--out",
                        str(out),
                        "--channel",
                        "stable",
                        "--rollout",
                        "20",
                        "--version",
                        "2026121399",
                    ]
                )
            self.assertEqual(code, 0)
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["channel"], "stable")
            self.assertEqual(manifest["rollout"], 20)
            self.assertIn("resource/base/templates.json", manifest["files"])
            self.assertIn("data/index/servant_index.json", manifest["files"])

    def test_invalid_rollout_rejected(self) -> None:
        from tools.build_update_manifest import main

        with tempfile.TemporaryDirectory() as tmp:
            code = main(
                [
                    "--assets",
                    str(Path(tmp) / "assets"),
                    "--data",
                    str(Path(tmp) / "data"),
                    "--out",
                    str(Path(tmp) / "out"),
                    "--rollout",
                    "101",
                ]
            )
            self.assertEqual(code, 2)

    def test_json_is_normalized_to_lf(self) -> None:
        from tools.build_update_manifest import main

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets = root / "assets" / "resource"
            data = root / "data"
            _write(assets / "base" / "templates.json", b'{\r\n  "a": 1\r\n}\r\n')
            out = root / "publish" / "stable"
            with redirect_stdout(StringIO()):
                code = main(
                    [
                        "--assets",
                        str(assets),
                        "--data",
                        str(data),
                        "--out",
                        str(out),
                        "--version",
                        "2026121399",
                    ]
                )
            self.assertEqual(code, 0)
            payload = (out / "resource/base/templates.json").read_bytes()
            self.assertEqual(payload, b'{\n  "a": 1\n}\n')
            manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["files"]["resource/base/templates.json"]["size"], len(payload))
            self.assertEqual(
                manifest["files"]["resource/base/templates.json"]["sha256"],
                _sha(payload),
            )


if __name__ == "__main__":
    unittest.main()
