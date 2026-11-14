"""MuMu 原生截图；句柄由刷取线程持有，返回独立的 RGB 图像。"""
import ctypes
import os
from pathlib import Path
import threading

from PIL import Image


class CaptureUnavailable(RuntimeError):
    """当前安装或系统没有原生截图能力，本局无需反复加载接口。"""


class MuMuCapture:
    def __init__(self, mumu_dir, index, package):
        self.owner = threading.get_ident()
        self.handle = 0
        self._dll_dir = None
        if os.name != "nt" or ctypes.sizeof(ctypes.c_void_p) != 8:
            raise CaptureUnavailable("原生截图需要 Windows 64 位环境")
        nx_main = Path(mumu_dir)
        self.path = nx_main / "sdk" / "external_renderer_ipc.dll"
        if not self.path.is_file():
            raise CaptureUnavailable("当前 MuMu 安装未提供原生截图接口")
        try:
            try:
                self._dll_dir = os.add_dll_directory(str(self.path.parent))
                self.dll = ctypes.CDLL(str(self.path))
            except OSError as error:
                raise CaptureUnavailable("MuMu 原生截图库无法加载: %s" % error) from error
            self.dll.nemu_connect.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
            self.dll.nemu_connect.restype = ctypes.c_int
            self.dll.nemu_disconnect.argtypes = [ctypes.c_int]
            self.dll.nemu_disconnect.restype = None
            self.dll.nemu_capture_display.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_int,
                ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.c_void_p]
            self.dll.nemu_capture_display.restype = ctypes.c_int
            self.handle = self.dll.nemu_connect(str(nx_main.parent), int(index))
            if self.handle <= 0:
                self.handle = 0
                raise RuntimeError("MuMu 快速截图连接未建立")
            self.display = 0
            if hasattr(self.dll, "nemu_get_display_id"):
                self.dll.nemu_get_display_id.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
                self.dll.nemu_get_display_id.restype = ctypes.c_int
                self.display = self.dll.nemu_get_display_id(self.handle, package.encode("utf-8"), 0)
                if self.display < 0:
                    raise RuntimeError("未找到游戏显示画面")
            self.width, self.height = ctypes.c_int(), ctypes.c_int()
            status = self.dll.nemu_capture_display(self.handle, self.display, 0,
                ctypes.byref(self.width), ctypes.byref(self.height), None)
            if status or not (200 <= self.width.value <= 4096 and 200 <= self.height.value <= 4096):
                raise RuntimeError("MuMu 快速截图尺寸无效")
            self.dimensions = (self.width.value, self.height.value)
            self.size = self.width.value * self.height.value * 4
            self.buffer = ctypes.create_string_buffer(self.size)
        except BaseException:
            self.close()
            raise

    def _check_owner(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError("快速截图句柄须由创建它的线程使用和释放")

    def read(self):
        self._check_owner()
        if not self.handle:
            raise RuntimeError("快速截图句柄已关闭")
        status = self.dll.nemu_capture_display(self.handle, self.display, self.size,
            ctypes.byref(self.width), ctypes.byref(self.height), self.buffer)
        if status or (self.width.value, self.height.value) != self.dimensions:
            raise RuntimeError("快速截图失败或画面尺寸改变")
        rgba = Image.frombytes("RGBA", self.dimensions, self.buffer.raw)
        return rgba.transpose(Image.Transpose.FLIP_TOP_BOTTOM).convert("RGB")

    def close(self):
        self._check_owner()
        try:
            if self.handle:
                handle, self.handle = self.handle, 0
                self.dll.nemu_disconnect(handle)
        finally:
            if self._dll_dir is not None:
                directory, self._dll_dir = self._dll_dir, None
                directory.close()
