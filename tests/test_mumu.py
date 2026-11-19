"""MuMu 目录和实例选择回归，使用临时文件及模拟管理命令。"""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bot.device import Device
from bot.mumu import MuMuError, find_mumu


class MuMuDirectoryTests(unittest.TestCase):
    def test_quoted_parent_resolves_only_when_it_contains_one_installation(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            first = parent / "自定义 MuMu" / "nx_main"
            first.mkdir(parents=True)
            for name in ("MuMuManager.exe", "adb.exe"):
                (first / name).touch()
            expected = (first / "MuMuManager.exe", first / "adb.exe")
            for path in (parent, f'"{parent}"', f'“{parent}”'):
                with self.subTest(path=path):
                    self.assertEqual(find_mumu(path), expected)

            second = parent / "MuMu 测试版" / "shell"
            second.mkdir(parents=True)
            for name in ("MuMuManager.exe", "adb.exe"):
                (second / name).touch()
            self.assertEqual(find_mumu(parent), (None, None))
            self.assertEqual(find_mumu(first.parent), expected)

    def test_registered_install_wins_over_common_path_and_accepts_install_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registered = root / "自定义安装" / "nx_main"
            common = root / "common"
            for folder in (registered, common):
                folder.mkdir(parents=True)
                (folder / "MuMuManager.exe").touch()
                (folder / "adb.exe").touch()
            with patch("bot.mumu._registered_dirs", return_value=[registered.parent]), \
                 patch("bot.mumu._common_dirs", return_value=[common]):
                expected = (registered / "MuMuManager.exe", registered / "adb.exe")
                self.assertEqual(find_mumu(), expected)
                self.assertEqual(find_mumu(registered.parent), expected)
                self.assertEqual(find_mumu(common), (common / "MuMuManager.exe", common / "adb.exe"))

    def test_missing_adb_uses_complete_auto_candidate_but_respects_a_manual_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stale = root / "stale"
            fallback = root / "fallback" / "shell"
            stale.mkdir()
            fallback.mkdir(parents=True)
            (stale / "MuMuManager.exe").touch()
            (fallback / "mumu-cli.exe").touch()
            (fallback / "adb.exe").touch()
            with patch("bot.mumu._registered_dirs", return_value=[stale]), \
                 patch("bot.mumu._common_dirs", return_value=[fallback.parent]), \
                 patch("bot.device.subprocess.run") as run:
                self.assertEqual(find_mumu(), (fallback / "mumu-cli.exe", fallback / "adb.exe"))
                with self.assertRaisesRegex(MuMuError, "缺少 adb.exe"):
                    Device(mumu_dir=stale)
                run.assert_not_called()


class MuMuInstanceTests(unittest.TestCase):
    def setUp(self):
        directory = Path("MuMu") / "nx_main"
        paths = patch("bot.device.find_mumu", return_value=(directory / "MuMuManager.exe",
                                                            directory / "adb.exe"))
        paths.start()
        self.addCleanup(paths.stop)

    def test_single_offline_android_15_instance_uses_its_id_to_launch_and_connect(self):
        offline = {"index": "1", "android_version": "15.0", "error_code": 0,
                   "is_process_started": False, "is_android_started": False}
        online = dict(offline, is_process_started=True, is_android_started=True, adb_port=16416)
        with patch.object(Device, "_run_mgr", side_effect=[
                json.dumps({"1": offline}), json.dumps(offline), "", json.dumps(online),
                json.dumps(online)]) as manager, \
             patch.object(Device, "_stop_sleep", return_value=False), \
             patch.object(Device, "_adb", side_effect=["", "", "127.0.0.1:16416\tdevice\n"]) as adb:
            device = Device(log=lambda _: None)
            self.assertEqual(device.index, 1)
            self.assertFalse(device.is_running())
            self.assertTrue(device.launch())
            self.assertTrue(device.connect())
        self.assertEqual([call.args[0] for call in manager.call_args_list], [
            ["info", "-v", "all"], ["info", "-v", "1"], ["control", "-v", "1", "launch"],
            ["info", "-v", "1"], ["info", "-v", "1"]])
        self.assertEqual(adb.call_args_list[1].args[0], ["connect", "127.0.0.1:16416"])

    def test_multiple_instances_need_a_valid_explicit_choice(self):
        listing = {"0": {"index": "0", "is_android_started": True},
                   "1": {"index": "1", "is_android_started": False}}
        with patch.object(Device, "_run_mgr", return_value=json.dumps(listing)) as manager:
            with self.assertRaisesRegex(MuMuError, "多个.*0、1"):
                Device()
            with self.assertRaisesRegex(MuMuError, "不存在.*0、1"):
                Device(index=2)
            self.assertEqual(Device(index=1, log=lambda _: None).index, 1)
        self.assertEqual([call.args[0] for call in manager.call_args_list], [["info", "-v", "all"]] * 3)

    def test_failed_manager_output_does_not_select_an_instance(self):
        output = b'{"1": {"index": "1"}}'
        with patch("bot.device.subprocess.run", return_value=subprocess.CompletedProcess([], 1, output)):
            with self.assertRaisesRegex(MuMuError, "无法读取 MuMu 实例列表"):
                Device(log=lambda _: None)
