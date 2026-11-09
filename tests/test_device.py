"""连接、截图分流和停止；命令输出均为离线模拟。"""
import io
import struct
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from bot.device import Device


class DeviceConnectionTests(unittest.TestCase):
    def test_available_connection_skips_reconnect(self):
        dev = Device.__new__(Device)
        dev.serial = "offline-fake"
        dev._alive = Mock(return_value=True)
        dev.connect = Mock()
        dev.heal = Mock()
        self.assertTrue(dev._ensure())
        dev.connect.assert_not_called()
        dev.heal.assert_not_called()

    def test_new_successful_connection_does_not_heal(self):
        dev = Device.__new__(Device)
        dev.serial = None
        dev.connect = Mock(return_value=True)
        dev.heal = Mock()
        self.assertTrue(dev._ensure())
        dev.connect.assert_called_once()
        dev.heal.assert_not_called()

    def test_failed_or_dead_connection_still_heals(self):
        for serial in (None, "offline-fake"):
            for healed in (False, True):
                with self.subTest(serial=serial, healed=healed):
                    dev = Device.__new__(Device)
                    dev.serial = serial
                    dev._alive = Mock(return_value=False)
                    dev.connect = Mock(return_value=False)
                    dev.heal = Mock(return_value=healed)
                    self.assertEqual(dev._ensure(), healed)
                    dev.heal.assert_called_once()


class DeviceCommandTests(unittest.TestCase):
    def setUp(self):
        self.dev = Device.__new__(Device)
        self.dev.adb_path = "offline-adb.exe"
        self.dev._adb_env = {}
        self.dev.serial = "offline-fake"

    def test_tap_reports_command_failure_and_never_resends_input(self):
        self.dev._ensure = Mock(return_value=True)
        self.dev._adb_result = Mock(return_value=(False, b''))
        self.assertFalse(self.dev.tap(748, 526, jitter=0))
        self.dev._adb_result.assert_called_once_with(
            ['-s', 'offline-fake', 'shell', 'input tap 748 526'], timeout=30)

    def test_stopped_tap_does_not_connect_or_send_input(self):
        self.dev.stop_event = threading.Event()
        self.dev.stop_event.set()
        self.dev._ensure = Mock()
        self.dev._adb_result = Mock()
        self.assertFalse(self.dev.tap(748, 526, jitter=0))
        self.dev._ensure.assert_not_called()
        self.dev._adb_result.assert_not_called()

    def test_stop_during_connection_check_prevents_tap(self):
        self.dev.stop_event = threading.Event()
        def connected():
            self.dev.stop_event.set()
            return True
        self.dev._ensure = Mock(side_effect=connected)
        self.dev._adb_result = Mock()
        self.assertFalse(self.dev.tap(748, 526, jitter=0))
        self.dev._adb_result.assert_not_called()

    def test_command_status_and_legacy_output_are_both_preserved(self):
        for code in (0, 1):
            with self.subTest(code=code), patch("bot.device.subprocess.run") as run:
                run.return_value = subprocess.CompletedProcess([], code, b"message\n")
                self.assertEqual(self.dev._adb_result(["devices"]), (code == 0, b"message\n"))
                self.assertEqual(self.dev._adb(["devices"]), "message\n")
                self.assertEqual(self.dev._adb(["devices"], binary=True), b"message\n")

    def test_timeout_is_a_failed_command_with_empty_output(self):
        with patch("bot.device.subprocess.run", side_effect=subprocess.TimeoutExpired("adb", 1)):
            self.assertEqual(self.dev._adb_result(["devices"]), (False, b""))
            self.assertEqual(self.dev._adb(["devices"]), "")

    def test_alive_needs_successful_command_and_an_ok_line(self):
        for result, expected in (((True, b"ok\r\n"), True),
                                 ((True, b"daemon message\nok\n"), True),
                                 ((False, b"ok\n"), False),
                                 ((True, b"not ok\n"), False)):
            with self.subTest(result=result):
                self.dev._adb_result = Mock(return_value=result)
                self.assertEqual(self.dev._alive(), expected)


class DeviceCaptureTests(unittest.TestCase):
    def setUp(self):
        self.dev = Device.__new__(Device)
        self.dev.serial = "offline-fake"
        self.dev.stop_event = threading.Event()
        self.dev.log = Mock()
        self.dev.connect = Mock(return_value=True)
        self.dev.heal = Mock(return_value=False)
        image = Image.new("RGB", (200, 200), (19, 34, 56))
        self.raw = struct.pack("<IIII", 200, 200, 1, 0) + image.convert("RGBA").tobytes()
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
        self.png = buffer.getvalue()
        self.calls = []

    def respond(self, raw=(), png=(), alive=()):
        responses = {"raw": list(raw), "png": list(png), "alive": list(alive)}

        def run(args, timeout=40):
            if args[-3:] == ["exec-out", "screencap", "-p"]:
                kind = "png"
            elif args[-2:] == ["exec-out", "screencap"]:
                kind = "raw"
            elif args[-2:] == ["shell", "echo ok"]:
                kind = "alive"
            else:
                self.fail("unexpected command: %r" % args)
            self.calls.append(kind)
            self.assertTrue(responses[kind], "unexpected extra %s command" % kind)
            response = responses[kind].pop(0)
            return response() if callable(response) else response

        self.dev._adb_result = Mock(side_effect=run)

    def assert_image(self, image):
        self.assertIsNotNone(image)
        self.assertEqual(image.mode, "RGB")
        self.assertEqual(image.size, (200, 200))
        self.assertEqual(image.getpixel((0, 0)), (19, 34, 56))

    def test_valid_raw_capture_has_no_preflight_probe(self):
        self.respond(raw=[(True, self.raw)])
        self.assert_image(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw"])
        self.dev.connect.assert_not_called()
        self.dev.heal.assert_not_called()

    def test_missing_serial_connects_before_capture(self):
        self.dev.serial = None

        def connect():
            self.dev.serial = "offline-fake"
            return True

        self.dev.connect.side_effect = connect
        self.respond(raw=[(True, self.raw)])
        self.assert_image(self.dev.screenshot())
        self.dev.connect.assert_called_once()
        self.assertEqual(self.calls, ["raw"])
        self.dev.heal.assert_not_called()

    def test_initial_connect_failure_stops_after_failed_recovery(self):
        self.dev.serial = None
        self.dev.connect.return_value = False
        self.respond()
        self.assertIsNone(self.dev.screenshot())
        self.dev.heal.assert_called_once()
        self.assertEqual(self.calls, [])

    def test_bad_raw_with_live_connection_uses_png_without_healing(self):
        for result in ((True, b""), (True, b"unrecognized image"), (False, b"capture error")):
            with self.subTest(result=result):
                self.calls.clear()
                self.respond(raw=[result], alive=[(True, b"ok\n")], png=[(True, self.png)])
                self.assert_image(self.dev.screenshot())
                self.assertEqual(self.calls, ["raw", "alive", "png"])
                self.dev.heal.assert_not_called()
        notices = [call for call in self.dev.log.call_args_list if "尝试 PNG" in call.args[0]]
        self.assertEqual(len(notices), 1)

    def test_failed_command_does_not_accept_even_valid_looking_raw_data(self):
        self.respond(raw=[(False, self.raw)], alive=[(True, b"ok\n")], png=[(True, self.png)])
        self.assert_image(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw", "alive", "png"])

    def test_dead_connection_stops_after_one_failed_recovery(self):
        self.respond(raw=[(False, b"")], alive=[(False, b"offline")])
        self.assertIsNone(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw", "alive"])
        self.dev.heal.assert_called_once()

    def test_recovered_connection_retries_raw_once(self):
        self.dev.heal.return_value = True
        self.respond(raw=[(False, b""), (True, self.raw)], alive=[(False, b"offline")])
        self.assert_image(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw", "alive", "raw"])
        self.dev.heal.assert_called_once()

    def test_bad_raw_after_recovery_can_still_use_png(self):
        self.dev.heal.return_value = True
        self.respond(raw=[(False, b""), (True, b"bad format")],
                     alive=[(False, b"offline"), (True, b"ok\n")], png=[(True, self.png)])
        self.assert_image(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw", "alive", "raw", "alive", "png"])
        self.dev.heal.assert_called_once()

    def test_second_disconnection_after_raw_recovery_does_not_recover_again(self):
        self.dev.heal.return_value = True
        self.respond(raw=[(False, b""), (False, b"")], alive=[(False, b""), (False, b"")])
        self.assertIsNone(self.dev.screenshot())
        self.dev.heal.assert_called_once()
        self.assertNotIn("png", self.calls)

    def test_png_disconnection_can_use_the_single_recovery_budget(self):
        self.dev.heal.return_value = True
        self.respond(raw=[(True, b"bad raw")], png=[(False, b""), (True, self.png)],
                     alive=[(True, b"ok\n"), (False, b"")])
        self.assert_image(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw", "alive", "png", "alive", "png"])
        self.dev.heal.assert_called_once()

    def test_png_cannot_start_another_recovery_after_raw_used_it(self):
        self.dev.heal.return_value = True
        self.respond(raw=[(False, b""), (True, b"bad raw")], png=[(False, b"")],
                     alive=[(False, b""), (True, b"ok\n"), (False, b"")])
        self.assertIsNone(self.dev.screenshot())
        self.dev.heal.assert_called_once()

    def test_initial_connection_recovery_counts_toward_the_same_budget(self):
        self.dev.serial = None
        self.dev.connect.return_value = False
        self.dev.heal.return_value = True
        self.respond(raw=[(False, b"")], alive=[(False, b"")])
        self.assertIsNone(self.dev.screenshot())
        self.dev.heal.assert_called_once()

    def test_corrupt_png_is_retried_without_reconnecting_live_device(self):
        corrupt = b"\x89PNG\r\n\x1a\ninvalid image body"
        self.respond(raw=[(True, b"bad raw")], png=[(True, corrupt), (True, self.png)],
                     alive=[(True, b"ok\n"), (True, b"ok\n")])
        self.assert_image(self.dev.screenshot())
        self.assertEqual(self.calls.count("png"), 2)
        self.dev.heal.assert_not_called()

    def test_three_failed_png_reads_end_without_a_final_pointless_reconnect(self):
        self.respond(raw=[(True, b"bad raw")], png=[(False, b"")] * 3,
                     alive=[(True, b"ok\n")] * 3)
        self.assertIsNone(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw", "alive", "png", "alive", "png", "alive", "png"])
        self.dev.heal.assert_not_called()

    def test_png_shell_line_ending_fix_is_preserved(self):
        mangled = self.png.replace(b"\n", b"\r\n")
        self.respond(raw=[(True, b"bad raw")], png=[(True, mangled)], alive=[(True, b"ok\n")])
        self.assert_image(self.dev.screenshot())

    def test_stop_before_capture_issues_no_commands(self):
        self.dev.stop_event.set()
        self.respond()
        self.assertIsNone(self.dev.screenshot())
        self.assertEqual(self.calls, [])
        self.dev.heal.assert_not_called()

    def test_stop_during_capture_or_probe_does_not_start_recovery(self):
        for stage in ("raw", "probe", "png"):
            with self.subTest(stage=stage):
                self.dev.stop_event.clear()
                self.calls.clear()

                def stop():
                    self.dev.stop_event.set()
                    return {"raw": (True, self.raw), "probe": (False, b""),
                            "png": (True, self.png)}[stage]

                self.respond(raw=[stop] if stage == "raw" else [(False, b"")],
                             alive=[stop] if stage == "probe" else [(True, b"ok\n")] if stage == "png" else [],
                             png=[stop] if stage == "png" else [])
                self.assertIsNone(self.dev.screenshot())
                self.dev.heal.assert_not_called()

    def test_stop_after_recovery_does_not_issue_another_capture(self):
        def stop():
            self.dev.stop_event.set()
            return True

        self.dev.heal.side_effect = stop
        self.respond(raw=[(False, b"")], alive=[(False, b"")])
        self.assertIsNone(self.dev.screenshot())
        self.assertEqual(self.calls, ["raw", "alive"])


class DeviceHealTests(unittest.TestCase):
    def setUp(self):
        self.dev = Device.__new__(Device)
        self.dev.serial = "offline-fake"
        self.dev.stop_event = threading.Event()
        self.dev.log = Mock()
        self.dev._adb = Mock()
        self.dev._alive = Mock(return_value=False)
        self.dev._stop_sleep = Mock(return_value=False)

    def test_successful_recovery_keeps_existing_waits_and_stops_after_success(self):
        self.dev._alive.return_value = True
        self.assertTrue(self.dev.heal())
        self.assertEqual([call.args[0] for call in self.dev._stop_sleep.call_args_list], [1, 1, 3])
        self.assertEqual(self.dev._adb.call_count, 4)

    def test_failed_recovery_is_still_limited_to_three_rounds(self):
        self.assertFalse(self.dev.heal())
        self.assertEqual(self.dev._alive.call_count, 3)
        self.assertEqual(sum(call.args[0] for call in self.dev._stop_sleep.call_args_list), 15)

    def test_stop_before_recovery_issues_no_commands(self):
        self.dev.stop_event.set()
        self.assertFalse(self.dev.heal())
        self.dev._adb.assert_not_called()

    def test_stop_during_wait_prevents_more_recovery_commands(self):
        def stopped_wait(seconds):
            self.dev.stop_event.set()
            return True

        self.dev._stop_sleep.side_effect = stopped_wait
        self.assertFalse(self.dev.heal())
        self.assertEqual([call.args[0] for call in self.dev._adb.call_args_list],
                         [["disconnect"], ["kill-server"]])
        self.dev._alive.assert_not_called()


if __name__ == "__main__":
    unittest.main()
