"""定位 Windows 上的 MuMu 安装。目录查找不启动模拟器。"""

import os
import json
import re
import subprocess
from itertools import chain
from pathlib import Path


class MuMuError(RuntimeError):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _registered_dirs():
    if os.name != "nt":
        return
    import winreg
    uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view) as parent:
                    for i in range(winreg.QueryInfoKey(parent)[0]):
                        try:
                            with winreg.OpenKey(parent, winreg.EnumKey(parent, i), 0, winreg.KEY_READ | view) as item:
                                name = str(winreg.QueryValueEx(item, "DisplayName")[0] or "")
                                if not re.search(r"mumu|木木模拟器", name, re.IGNORECASE):
                                    continue
                                for field in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                    try:
                                        value = os.path.expandvars(str(winreg.QueryValueEx(item, field)[0] or ""))
                                    except OSError:
                                        continue
                                    if field == "InstallLocation" and value.strip():
                                        yield Path(value.strip().strip('"'))
                                    elif field != "InstallLocation":
                                        match = re.match(r'^\s*"?(?P<exe>[a-z]:[\\/][^"\r\n]*?\.exe)(?=[" ,\t]|$)',
                                                         value, re.IGNORECASE)
                                        if match:
                                            yield Path(match["exe"]).parent
                        except OSError:
                            continue
            except OSError:
                continue


def _common_dirs():
    roots = [os.environ.get(var) for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)")]
    roots += [fr"{drive}:\{directory}" for drive in "CDE"
              for directory in ("Program Files", "Program Files (x86)")]
    for root in filter(None, roots):
        for name in ("MuMu", "MuMuPlayer", "MuMuPlayer-12.0", "MuMu Player 12", "MuMuPlayerGlobal"):
            yield Path(root) / "Netease" / name


def normalize_mumu_path(value):
    path = str(value or "").strip()
    quotes = {'"': '"', "'": "'", "“": "”", "‘": "’"}
    if len(path) >= 2 and quotes.get(path[0]) == path[-1]:
        path = path[1:-1].strip()
    return os.path.expanduser(os.path.expandvars(path))


def _find_first_installation(folders):
    seen = set()
    missing_adb = None
    for folder in folders:
        for candidate in (folder, folder / "nx_main", folder / "shell"):
            key = os.path.normcase(str(candidate))
            if key in seen:
                continue
            seen.add(key)
            try:
                if not candidate.is_absolute():
                    continue
                for executable in ("MuMuManager.exe", "mumu-cli.exe"):
                    manager = candidate / executable
                    if not manager.is_file():
                        continue
                    adb = candidate / "adb.exe"
                    if adb.is_file():
                        return manager, adb
                    if missing_adb is None:
                        missing_adb = manager
            except (OSError, ValueError):
                continue
    return missing_adb, None


def find_mumu(preferred=None):
    """自动模式优先查安装登记；手动模式还可定位所选目录下的唯一安装。"""
    if not preferred:
        return _find_first_installation(chain(_registered_dirs(), _common_dirs()))

    folder = Path(normalize_mumu_path(preferred))
    manager, adb = _find_first_installation((folder,))
    if adb or not folder.is_absolute() or folder == folder.parent:
        return manager, adb

    # 只查看所选目录的一级子目录，跳过已经核对的程序目录。
    found = None
    try:
        for child in folder.iterdir():
            if child.name.lower() in ("nx_main", "shell") or not child.is_dir():
                continue
            pair = _find_first_installation((child,))
            if pair[1]:
                if found is not None:
                    return None, None
                found = pair
    except (OSError, ValueError):
        return manager, adb
    return found if found else (manager, adb)


def installation_files(directory):
    manager, adb = find_mumu(directory)
    if not manager:
        message = ("所选目录没有找到 MuMu 管理程序，请在设置中重新选择安装目录。"
                   if directory else "未找到 MuMu，请在设置中选择安装目录。")
        raise MuMuError(message, "未找到 MuMu")
    if not adb:
        raise MuMuError("MuMu 管理程序所在目录缺少 adb.exe，请在设置中核对路径。", "缺少 ADB")
    return manager, adb


def run_manager(manager, args, timeout, log):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        result = subprocess.run([str(manager), *args], cwd=str(manager.parent), timeout=timeout,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
    except subprocess.TimeoutExpired:
        log("[device] MuMu 管理命令等待超时")
        return ""
    if result.returncode:
        log("[device] MuMu 管理命令失败（退出代码 %d）" % result.returncode)
        return ""
    return result.stdout.decode("utf-8", "replace")


def read_instances(read_command):
    try:
        output = read_command(["info", "-v", "all"], timeout=8)
        listing, _ = json.JSONDecoder().raw_decode(output[output.index("{"):])
    except (OSError, ValueError) as error:
        raise MuMuError("无法读取 MuMu 设备列表，请确认模拟器可以正常打开。", "读取 MuMu 失败") from error
    if listing.get("error_code") not in (None, 0, "0"):
        raise MuMuError("MuMu 管理程序无法列出设备，错误码 %s。" % listing["error_code"], "读取 MuMu 失败")
    devices = []
    for key, item in listing.items():
        if not key.isascii() or not key.isdecimal():
            continue
        if not isinstance(item, dict) or str(item.get("index", key)) != key:
            raise MuMuError("MuMu 返回的设备列表格式异常。", "读取 MuMu 失败")
        name = item.get("name")
        devices.append((int(key), name.strip() if isinstance(name, str) else ""))
    if not devices:
        raise MuMuError("MuMu 没有可用设备，请打开 MuMu 多开管理确认。", "缺少 MuMu 设备")
    return sorted(devices)


def list_instances(directory):
    manager, _ = installation_files(directory)
    return read_instances(lambda args, timeout: run_manager(manager, args, timeout, lambda _: None))
