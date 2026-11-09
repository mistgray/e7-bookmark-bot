"""原生截图切换、停止、线程归属及像素持有；不连接真实模拟器。"""
import ctypes
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch

from PIL import Image

from bot.capture import MuMuCapture
from bot.device import Device,GAME_PKG


class NativeDeviceTests(unittest.TestCase):
    def setUp(self):
        self.image=Image.new("RGB",(1280,720),(10,20,30))
        self.device=Device.__new__(Device)
        self.device.index=3;self.device.mgr=Path("MuMu/nx_main/MuMuManager.exe")
        self.device.stop_event=threading.Event();self.device.log=Mock()
        self.device._native_capture=None;self.device._fast_capture_attempted=False
        self.device._screenshot_adb=Mock(return_value=self.image)
        self.capture=SimpleNamespace(read=Mock(return_value=self.image),close=Mock())
        self.factory=patch("bot.capture.MuMuCapture",return_value=self.capture).start()
        self.addCleanup(patch.stopall)

    def test_regular_capture_does_not_load_native_library(self):
        self.assertIs(self.device.screenshot(),self.image)
        self.factory.assert_not_called()

    def test_native_uses_configured_installation_and_instance(self):
        self.assertTrue(self.device.start_fast_capture())
        self.factory.assert_called_once_with(self.device.mgr.parent,3,GAME_PKG)
        self.assertIs(self.device.screenshot(),self.image)
        self.device._screenshot_adb.assert_not_called()

    def test_missing_interface_falls_back_without_repeated_attempts(self):
        self.factory.side_effect=OSError("missing interface")
        self.assertFalse(self.device.start_fast_capture())
        self.assertFalse(self.device.start_fast_capture())
        self.factory.assert_called_once()
        self.assertIs(self.device.screenshot(),self.image)

    def test_native_failure_closes_handle_and_reads_fresh_adb_frame(self):
        self.assertTrue(self.device.start_fast_capture())
        self.capture.read.side_effect=RuntimeError("disconnected")
        self.assertIs(self.device.screenshot(),self.image)
        self.capture.close.assert_called_once()
        self.assertFalse(self.device.fast_capture_active)
        self.assertIs(self.device.screenshot(),self.image)
        self.assertEqual(self.device._screenshot_adb.call_count,2)

    def test_dimension_change_falls_back(self):
        self.assertTrue(self.device.start_fast_capture())
        self.capture.read.return_value=Image.new("RGB",(720,1280))
        self.assertIs(self.device.screenshot(),self.image)
        self.capture.close.assert_called_once()

    def test_stop_before_initialization_or_capture_performs_no_work(self):
        self.device.stop_event.set()
        self.assertFalse(self.device.start_fast_capture())
        self.assertIsNone(self.device.screenshot())
        self.factory.assert_not_called();self.device._screenshot_adb.assert_not_called()

    def test_stop_during_native_capture_discards_frame(self):
        self.assertTrue(self.device.start_fast_capture())
        def stopped():
            self.device.stop_event.set();return self.image
        self.capture.read.side_effect=stopped
        self.assertIsNone(self.device.screenshot())
        self.device._screenshot_adb.assert_not_called()

    def test_close_is_idempotent(self):
        self.assertTrue(self.device.start_fast_capture())
        self.device.close();self.device.close()
        self.capture.close.assert_called_once()

    def test_only_explicit_recovery_reconnects_after_close(self):
        self.assertTrue(self.device.start_fast_capture())
        self.device.close()
        self.assertFalse(self.device.start_fast_capture())
        self.assertTrue(self.device.start_fast_capture(retry=True))
        self.assertEqual(self.factory.call_count, 2)
        self.assertTrue(self.device.fast_capture_active)

    def test_stop_before_explicit_reconnect_does_not_create_handle(self):
        self.assertTrue(self.device.start_fast_capture())
        self.device.close()
        self.device.stop_event.set()
        self.assertFalse(self.device.start_fast_capture(retry=True))
        self.factory.assert_called_once()


class NativePixelTests(unittest.TestCase):
    def setUp(self):
        self.capture=MuMuCapture.__new__(MuMuCapture)
        self.capture.owner=threading.get_ident();self.capture.handle=7;self.capture.display=0
        self.capture.width=ctypes.c_int(2);self.capture.height=ctypes.c_int(2)
        self.capture.dimensions=(2,2);self.capture.size=16
        self.capture.buffer=ctypes.create_string_buffer(bytes((255,0,0,255,0,255,0,255,0,0,255,255,255,255,255,255)),16)
        self.capture.dll=SimpleNamespace(nemu_capture_display=Mock(return_value=0),nemu_disconnect=Mock())
        self.capture._dll_dir=Mock()

    def test_image_is_flipped_rgb_and_owns_its_pixels(self):
        image=self.capture.read()
        self.assertEqual(image.mode,"RGB")
        self.assertEqual(image.getpixel((0,0)),(0,0,255))
        self.capture.buffer.raw=bytes(16)
        self.assertEqual(image.getpixel((0,0)),(0,0,255))

    def test_error_or_changed_dimensions_never_returns_image(self):
        self.capture.dll.nemu_capture_display.return_value=1
        with self.assertRaises(RuntimeError):self.capture.read()
        self.capture.dll.nemu_capture_display.return_value=0
        self.capture.width.value=3
        with self.assertRaises(RuntimeError):self.capture.read()

    def test_cross_thread_calls_are_rejected_before_native_work(self):
        self.capture.owner=-1
        with self.assertRaises(RuntimeError):self.capture.read()
        with self.assertRaises(RuntimeError):self.capture.close()
        self.capture.dll.nemu_capture_display.assert_not_called()
        self.capture.dll.nemu_disconnect.assert_not_called()

    def test_native_handle_and_dll_search_directory_close_once(self):
        directory=self.capture._dll_dir
        self.capture.close();self.capture.close()
        self.capture.dll.nemu_disconnect.assert_called_once_with(7)
        directory.close.assert_called_once()


if __name__=="__main__":unittest.main()
