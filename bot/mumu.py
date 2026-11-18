"""定位 Windows 上的 MuMu 安装。目录查找不启动模拟器。"""

import os
import re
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
                                if not re.search(r"\bmumu|木木模拟器", name, re.IGNORECASE):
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


def _candidate_dirs(preferred):
    if preferred:
        yield Path(os.path.expanduser(os.path.expandvars(str(preferred).strip().strip('"'))))
        return
    yield from _registered_dirs()
    yield from _common_dirs()


def find_mumu(preferred=None):
    """优先使用明确选择的目录。自动模式按安装登记、常见目录的顺序查找。"""
    seen = set()
    missing_adb = None
    for folder in _candidate_dirs(preferred):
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
