"""Maintenance guardrails: isolated source/data, clean builds and failure reports."""
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import maintenance


class MaintenanceTests(unittest.TestCase):
    def test_snapshot_preserves_edits_and_new_source_but_excludes_private_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            (root / ".gitignore").write_text("config.json\nbuilds/\n.venv/\n", encoding="utf-8")
            code = root / "bot.py"
            code.write_text("old", encoding="utf-8")
            maintenance.git(root, "add", ".gitignore", "bot.py")
            code.write_text("local edit", encoding="utf-8")
            (root / "new.py").write_text("new source", encoding="utf-8")
            (root / "config.json").write_text("private", encoding="utf-8")
            (root / "builds").mkdir()
            (root / "builds/program.exe").write_bytes(b"old build")
            destination = root / "builds/snapshot"
            hashes = maintenance.snapshot_source(root, destination)
            self.assertEqual(set(hashes), {".gitignore", "bot.py", "new.py"})
            self.assertEqual((destination / "bot.py").read_text(), "local edit")
            self.assertEqual(hashes["bot.py"], hashlib.sha256(b"local edit").hexdigest())
            self.assertFalse((destination / "config.json").exists())

    def test_isolated_environment_overrides_live_paths_without_changing_the_parent(self):
        # Windows 在恢复真实环境变量时会丢弃空值，测试只替换读取到的映射。
        live_environment = dict(os.environ, E7_HELPER_DATA_DIR="live-data", PYTHONPATH="local-tools")
        with patch.object(os, "environ", live_environment):
            env = maintenance.isolated_environment(Path("isolated"))
            self.assertEqual(env["E7_HELPER_DATA_DIR"], str(Path("isolated/test-data")))
            self.assertEqual(env["QT_QPA_PLATFORM"], "offscreen")
            self.assertNotIn("PYTHONPATH", env)
            self.assertEqual(os.environ["E7_HELPER_DATA_DIR"], "live-data")

    def _workspace(self, root):
        (root / "release").mkdir()
        (root / "release/program.exe").write_bytes(b"working release")
        return dict(commit="a" * 40, branch="main", dirty=False)

    def _snapshot(self, root, source):
        (source / "bot").mkdir(parents=True)
        (source / "bot/records.py").write_text("APP_VERSION = 'vtest'\n", encoding="utf-8")
        return {"bot/records.py": hashlib.sha256((source / "bot/records.py").read_bytes()).hexdigest()}

    def test_uncommitted_release_build_is_rejected_before_creating_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self._workspace(root)
            state["dirty"] = True
            with patch.object(maintenance, "check_environment", return_value={}), \
                 patch.object(maintenance, "source_state", return_value=state):
                with self.assertRaisesRegex(RuntimeError, "Uncommitted"):
                    maintenance.validate(root, "build")
            self.assertFalse((root / "builds").exists())
            self.assertEqual((root / "release/program.exe").read_bytes(), b"working release")
            maintenance.allow_build(state, allow_dirty=True)

    def test_failed_regressions_stop_packaging_and_preserve_the_existing_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self._workspace(root)
            with patch.object(maintenance, "check_environment", return_value={}), \
                 patch.object(maintenance, "source_state", return_value=state), \
                 patch.object(maintenance, "snapshot_source", side_effect=self._snapshot), \
                 patch.object(maintenance, "run_logged", side_effect=RuntimeError("test failed")) as run:
                with self.assertRaisesRegex(RuntimeError, "test failed"):
                    maintenance.validate(root, "build")
            self.assertEqual(run.call_count, 1)
            report = next((root / "builds").glob("*/manifest.json"))
            self.assertEqual(json.loads(report.read_text())["status"], "failed")
            self.assertFalse((report.parent / "dist").exists())
            self.assertEqual((root / "release/program.exe").read_bytes(), b"working release")

    def test_wrong_selftest_version_is_not_marked_as_a_validated_build(self):
        def command(arguments, cwd, log_file, env=None, timeout=None):
            if "_test" in arguments:
                maintenance.write_json(Path(arguments[-1]), dict(success=True, tests=1))
            elif "PyInstaller" in arguments:
                dist = Path(arguments[arguments.index("--distpath") + 1]) / "E7BookmarkBot"
                dist.mkdir(parents=True)
                (dist / "E7BookmarkBot.exe").write_bytes(b"new build")
            else:
                (Path(cwd) / "selftest_ok.txt").write_text("ok vwrong 2026-11-08", encoding="utf-8")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = self._workspace(root)
            with patch.object(maintenance, "check_environment", return_value={}), \
                 patch.object(maintenance, "source_state", return_value=state), \
                 patch.object(maintenance, "snapshot_source", side_effect=self._snapshot), \
                 patch.object(maintenance, "run_logged", side_effect=command):
                with self.assertRaisesRegex(RuntimeError, "expected version"):
                    maintenance.validate(root, "build")
            report = next((root / "builds").glob("*/manifest.json"))
            self.assertEqual(json.loads(report.read_text())["status"], "failed")
            self.assertFalse(next((report.parent / "dist").iterdir()).joinpath("build-manifest.json").exists())
            self.assertEqual((root / "release/program.exe").read_bytes(), b"working release")
