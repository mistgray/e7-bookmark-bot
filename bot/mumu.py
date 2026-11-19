"""定位 Windows 上的 MuMu 安装。目录查找不启动模拟器。"""

import os
import re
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
