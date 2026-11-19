"""共享文本记录、每局原始统计及故障上下文。全部使用标准库。"""
import ctypes
import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

from . import paths
from .luck import luck, luck_single

APP_VERSION = "v3.14.12"
LUCK_VERSION = "sample-adjusted-binomial-v1"


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def process_alive(pid):
    if pid == os.getpid():
        return True
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return ctypes.get_last_error() == 5  # 无查询权限时保留记录
        code = ctypes.c_ulong()
        try:
            return not kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)) or code.value == 259
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


class DataStore:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else paths.data_dir()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.last_error = ""
        self.connection = sqlite3.connect(str(self.root / "history.sqlite"), timeout=5,
                                          check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
                status TEXT NOT NULL, mode TEXT NOT NULL, source TEXT NOT NULL,
                target INTEGER NOT NULL, pid INTEGER NOT NULL, app_version TEXT NOT NULL,
                luck_version TEXT NOT NULL, refreshes INTEGER NOT NULL DEFAULT 0,
                bookmarks INTEGER NOT NULL DEFAULT 0, medals INTEGER NOT NULL DEFAULT 0,
                gold INTEGER NOT NULL DEFAULT 0, diamonds INTEGER NOT NULL DEFAULT 0,
                ref_count INTEGER NOT NULL DEFAULT 0, minutes REAL NOT NULL DEFAULT 0,
                stats_json TEXT NOT NULL DEFAULT '{}', evaluation_json TEXT,
                error TEXT NOT NULL DEFAULT '', log_path TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS purchases (
                id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
                occurred_at TEXT NOT NULL, refresh_index INTEGER NOT NULL,
                item TEXT NOT NULL, cumulative_count INTEGER NOT NULL,
                UNIQUE(run_id, item, cumulative_count)
            );
            CREATE INDEX IF NOT EXISTS runs_started ON runs(started_at);
        """)
        self.connection.commit()
        self.app_log = self.root / "logs" / datetime.now().strftime("%Y-%m-%d") / (
            "application_%d_%s.log" % (os.getpid(), uuid.uuid4().hex[:8]))
        self.recent = deque(maxlen=40)
        self.reconcile()

    def reconcile(self):
        with self.lock, self.connection:
            rows = self.connection.execute("SELECT id,pid FROM runs WHERE status='running'").fetchall()
            for row in rows:
                if not process_alive(row["pid"]):
                    self.connection.execute(
                        "UPDATE runs SET status='interrupted', error=? WHERE id=?",
                        ("进程已退出，未收到最终结算；保留最后确认的数据", row["id"]))

    def log(self, line, session=None):
        text = "[%s] %s\n" % (now(), line)
        destination = session.log_path if session else self.app_log
        with self.lock:
            (session.recent if session else self.recent).append(text.rstrip())
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("a", encoding="utf-8") as stream:
                    stream.write(text)
                return True
            except OSError as error:
                self.last_error = str(error)
                return False

    def start_run(self, mode, target, source, sink=None):
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        log_path = self.root / "logs" / datetime.now().strftime("%Y-%m-%d") / (run_id + ".log")
        with self.lock, self.connection:
            self.connection.execute(
                "INSERT INTO runs(id,started_at,status,mode,source,target,pid,app_version,luck_version,log_path) "
                "VALUES(?,?,'running',?,?,?,?,?,?,?)",
                (run_id, now(), mode, source, target, os.getpid(), APP_VERSION, LUCK_VERSION,
                 str(log_path.relative_to(self.root))))
        session = RunSession(self, run_id, mode, log_path, sink)
        session.log("[record] 本局编号: %s" % run_id)
        return session

    def cleanup_candidates(self):
        """当前程序日志和仍在运行的局均不进入清理清单。"""
        with self.lock:
            active = {row["id"] for row in self.connection.execute(
                "SELECT id,pid FROM runs WHERE status='running'") if process_alive(row["pid"])}
        result = []
        for directory in ("logs", "diagnostics", "legacy"):
            for file in (self.root / directory).rglob("*"):
                if not file.is_file() or file.is_symlink() or file == self.app_log:
                    continue
                if directory == "legacy" and file.suffix.lower() not in (".png", ".log", ".txt"):
                    continue
                if (any(part in active for part in file.relative_to(self.root).parts)
                        or file.name.partition(".")[0] in active):
                    continue
                if file.name.startswith("application_"):
                    try:
                        if process_alive(int(file.name.split("_")[1])):
                            continue
                    except (ValueError, IndexError):
                        continue
                result.append(file)
        return result

    def cleanup(self, remove=None):
        """程序运行时直接删除旧日志；失败保留原文件，历史与活跃记录受保护。"""
        # 再次核对清单，防止确认期间另一个入口启动新局。
        moved, failed = [], []
        for file in self.cleanup_candidates():
            try:
                resolved = file.resolve()
                relative = resolved.relative_to(self.root.resolve())
                (remove or Path.unlink)(resolved)
                moved.append(relative.as_posix())
            except (OSError, ValueError) as error:
                failed.append((str(file), str(error)))
        return moved, failed

    def history_page(self, days=0, include_abnormal=False, limit=50, offset=0, include_simulation=False):
        """分页列表与累计读取同一快照；模拟开关同时决定累计范围。"""
        from .history import evaluate, friendship_points
        self.reconcile()
        date_filter = ""
        params = []
        if days:
            date_filter = " AND julianday(started_at)>=julianday(?)"
            params.append((datetime.now().astimezone() - timedelta(days=days)).isoformat())
        normal = "status IN ('completed','stopped') AND error=''"
        base = ("mode IN ('real','simulation')" if include_simulation else "mode='real'") + date_filter
        visible = "status IN ('completed','stopped','failed','interrupted')" if include_abnormal else normal
        limit, offset = max(1, min(int(limit), 100)), max(0, int(offset))
        with self.lock:
            self.connection.execute("BEGIN")
            try:
                count = self.connection.execute("SELECT COUNT(*) FROM runs WHERE " + base +
                                                " AND " + visible, params).fetchone()[0]
                rows = self.connection.execute(
                    "SELECT id,started_at,ended_at,status,error,refreshes,bookmarks,medals,gold,diamonds,minutes,"
                    "evaluation_json,app_version,luck_version,source,log_path,mode FROM runs WHERE " + base +
                    " AND " + visible + " ORDER BY julianday(started_at) DESC,id DESC LIMIT ? OFFSET ?",
                    params + [limit, offset]).fetchall()
                summary = dict(self.connection.execute(
                    "SELECT COUNT(*) AS runs,COALESCE(SUM(refreshes),0) AS refreshes,"
                    "COALESCE(SUM(bookmarks),0) AS bookmarks,COALESCE(SUM(medals),0) AS medals,"
                    "COALESCE(SUM(gold),0) AS gold,COALESCE(SUM(diamonds),0) AS diamonds,"
                    "COALESCE(SUM(minutes),0) AS minutes FROM runs WHERE " + base + " AND " + normal,
                    params).fetchone())
                summary["friendship"] = sum(friendship_points(dict(row)) for row in self.connection.execute(
                    "SELECT stats_json FROM runs WHERE " + base + " AND " + normal, params))
            finally:
                self.connection.rollback()
        summary["evaluation"] = evaluate(summary["refreshes"], summary["bookmarks"], summary["medals"])
        return {"rows": [dict(row) for row in rows], "count": count, "summary": summary}

    def history_overview(self, days=0, include_simulation=False, recent=500):
        """汇总、趋势及近期统计共用快照，不受左栏分页影响。"""
        from .history import summarize, recent_result
        recent = int(recent)
        if recent not in (200, 500, 1000):
            raise ValueError("近期刷数必须为 200、500 或 1000")
        base = "mode IN ('real','simulation')" if include_simulation else "mode='real'"
        params = []
        if days:
            base += " AND julianday(started_at)>=julianday(?)"
            params.append((datetime.now().astimezone() - timedelta(days=days)).isoformat())
        base += " AND status IN ('completed','stopped') AND error=''"
        with self.lock:
            self.connection.execute("BEGIN")
            try:
                records = [dict(row) for row in self.connection.execute(
                    "SELECT id,started_at,mode,refreshes,bookmarks,medals,gold,diamonds,minutes,evaluation_json,stats_json "
                    "FROM runs WHERE " + base + " ORDER BY julianday(started_at) DESC,id DESC", params)]
                summary, trend = summarize(records, recent, self._partial_history_counts)
                latest = trend[-1]["recent_sample"] if trend else recent_result((), recent, self._partial_history_counts)
            finally:
                self.connection.rollback()
        return {"summary": summary, "trend": trend, "recent": latest}

    def _partial_history_counts(self, record, cutoff):
        """购买发生在刷新前：索引 0 对应第 1 刷，边界索引纳入近期。"""
        if record["mode"] == "simulation":
            raw = self.connection.execute("SELECT stats_json FROM runs WHERE id=?", (record["id"],)).fetchone()[0]
            try:
                hits = json.loads(raw)["simulation_hits"]
                positions = [hits["bookmarks"], hits["medals"]]
                if any(not isinstance(items, list) or len(items) != record[key] or
                       any(type(i) is not int or not 0 <= i < record["refreshes"] for i in items) or
                       len(set(items)) != len(items) for items, key in zip(positions, ("bookmarks", "medals"))):
                    return None
                return tuple(sum(i >= cutoff for i in items) for items in positions)
            except (ValueError, KeyError, TypeError):
                return None
        events = list(self.connection.execute(
            "SELECT item,refresh_index,cumulative_count FROM purchases WHERE run_id=?", (record["id"],)))
        result = []
        for item, key in (("mul_誓约书签", "bookmarks"), ("mul_神秘奖牌", "medals")):
            relevant = [event for event in events if event["item"] == item]
            if {e["cumulative_count"] for e in relevant} != set(range(1, record[key] + 1)) or any(
                    not 0 <= e["refresh_index"] <= record["refreshes"] for e in relevant):
                return None
            result.append(sum(e["refresh_index"] >= cutoff for e in relevant))
        return tuple(result)

    def history_record(self, run_id):
        with self.lock:
            row = self.connection.execute("SELECT * FROM runs WHERE id=? AND mode IN ('real','simulation')",
                                          (run_id,)).fetchone()
        return dict(row) if row else None

    def _history_path(self, relative):
        """单局删除只接受数据目录内部的普通路径，不跟随链接或目录联接。"""
        relative = Path(relative)
        if relative.is_absolute() or relative.drive or '..' in relative.parts or not relative.parts:
            raise ValueError("本局日志路径不正确，未删除记录")
        root = self.root.resolve()
        current = root
        for part in relative.parts:
            current = current / part
            try:
                info = current.lstat()
            except FileNotFoundError:
                continue
            if current.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError("本局日志包含文件链接，未删除记录")
        current.resolve().relative_to(root)
        return current

    def _history_artifacts(self, record):
        run_id = record['id']
        if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{8}', run_id):
            raise ValueError("本局编号不正确，未删除记录")
        relative = Path(record['log_path'])
        if (not relative.parts or relative.parts[0].lower() != 'logs' or
                relative.name.casefold() != (run_id + '.log').casefold()):
            raise ValueError("本局日志路径与记录不对应，未删除记录")
        files, directories = [], []
        for name in (relative, relative.with_suffix('.performance.json')):
            file = self._history_path(name)
            if file.exists():
                if not file.is_file() or file == self.app_log.resolve():
                    raise ValueError("本局日志不是可删除的单局文件")
                files.append(file)
        diagnostic = self._history_path(Path('diagnostics') / run_id)
        pending = [diagnostic] if diagnostic.exists() else []
        while pending:
            directory = pending.pop()
            if not directory.is_dir():
                raise ValueError("本局故障报告目录不正确，未删除记录")
            directories.append(directory)
            for child in sorted(directory.iterdir()):
                child = self._history_path(child.relative_to(self.root.resolve()))
                if child.is_dir():
                    pending.append(child)
                elif child.is_file():
                    files.append(child)
                else:
                    raise ValueError("本局故障报告包含无法删除的文件类型")
        return files, directories

    def delete_history(self, run_id, remove=None):
        """删除已结束的一局及其文件；文件清理失败时保留历史和购买明细供重试。"""
        with self.lock:
            self.connection.execute('BEGIN IMMEDIATE')
            try:
                row = self.connection.execute(
                    "SELECT * FROM runs WHERE id=? AND mode IN ('real','simulation')", (run_id,)).fetchone()
                if row is None:
                    self.connection.rollback()
                    return False
                if row['status'] == 'running':
                    raise ValueError("运行中的刷取记录不能删除，请结束任务后重试")
                files, directories = self._history_artifacts(dict(row))
                for file in files:
                    file = self._history_path(file.relative_to(self.root.resolve()))
                    try:
                        (remove or Path.unlink)(file)
                    except FileNotFoundError:
                        pass
                for directory in reversed(directories):
                    directory = self._history_path(directory.relative_to(self.root.resolve()))
                    try:
                        directory.rmdir()
                    except FileNotFoundError:
                        pass
                self.connection.execute('DELETE FROM purchases WHERE run_id=?', (run_id,))
                self.connection.execute('DELETE FROM runs WHERE id=?', (run_id,))
                self.connection.commit()
                return True
            except BaseException:
                self.connection.rollback()
                raise

    def close(self):
        with self.lock:
            self.connection.close()

    def import_legacy(self, source):
        """复制旧目录作归档，不伪造运行日期或导入运势历史。"""
        source = Path(source)
        if not source.is_dir() or source.is_symlink():
            return 0
        fingerprint = hashlib.sha256(str(source.resolve()).encode("utf-8")).hexdigest()[:12]
        destination = self.root / "legacy" / fingerprint
        copied = 0
        for file in source.rglob("*"):
            if not file.is_file() or file.is_symlink():
                continue
            relative = file.resolve().relative_to(source.resolve())
            target = destination / relative
            if target.exists():
                if hashlib.sha256(target.read_bytes()).digest() == hashlib.sha256(file.read_bytes()).digest():
                    continue
                # 同名旧文件后来更新时保留两份，避免覆盖已有归档。
                target = target.with_name(target.stem + "-" +
                    hashlib.sha256(file.read_bytes()).hexdigest()[:12] + target.suffix)
                if target.exists():
                    continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(file), str(target))
            copied += 1
        if destination.exists():
            (destination / "source.json").write_text(
                json.dumps({"source": str(source.resolve()), "imported_at": now(),
                            "note": "历史归档，缺少完整局信息，未计入运势历史"}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        return copied


def open_store():
    store = DataStore()
    # 隔离测试与打包自检不读取用户历史。
    if not os.environ.get("E7_HELPER_DATA_DIR"):
        try:
            store.import_legacy(paths.app_root() / "logs")
        except OSError as error:
            store.log("[!] 旧日志归档失败，原文件保留: %s" % error)
    return store


class RunSession:
    def __init__(self, store, run_id, mode, log_path, sink):
        self.store, self.id, self.mode = store, run_id, mode
        self.log_path, self.sink = log_path, sink
        self.recent = deque(maxlen=40)
        self.finished = False
        self.recording_error = ""
        self.incident_tags = set()
        self._incident_paths = {}
        self._warning_incident_tags = set()

    @property
    def diagnostic_dir(self):
        return self.store.root / "diagnostics" / self.id

    def log(self, line):
        saved = self.store.log(line, self)
        if self.sink:
            self.sink(line)
            if not saved and not self.recording_error:
                self.sink("[!] 日志写入失败: %s" % self.store.last_error)
        if not saved:
            self.recording_error = self.store.last_error

    def snapshot(self, stats, purchase=None):
        if self.finished:
            return
        found = dict(stats.get("found", {}))
        try:
            with self.store.lock, self.store.connection:
                self.store.connection.execute(
                    "UPDATE runs SET refreshes=?,bookmarks=?,medals=?,gold=?,diamonds=?,ref_count=?,"
                    "minutes=?,stats_json=? WHERE id=? AND status='running'",
                    (stats.get("refreshes", 0), found.get("mul_誓约书签", 0), found.get("mul_神秘奖牌", 0),
                     stats.get("spent_gold", 0), stats.get("spent_diamond", 0), stats.get("ref_count", 0),
                     stats.get("minutes", 0), json.dumps(stats, ensure_ascii=False), self.id))
                if purchase:
                    self.store.connection.execute(
                        "INSERT OR IGNORE INTO purchases(run_id,occurred_at,refresh_index,item,cumulative_count) "
                        "VALUES(?,?,?,?,?)", (self.id, now(), stats.get("refreshes", 0), purchase,
                                              found.get(purchase, 0)))
        except (sqlite3.Error, OSError) as error:
            self.recording_error = str(error)
            self.log("[!] 本局数据写入失败: %s" % error)

    def finish(self, stats, status, reason=""):
        with self.store.lock:
            if self.finished:
                return
            self.snapshot(stats or {})
            evaluation = None
            if self.mode in ("real", "simulation") and stats and stats.get("refreshes", 0):
                n = stats["refreshes"]
                bk = stats.get("found", {}).get("mul_誓约书签", 0)
                md = stats.get("found", {}).get("mul_神秘奖牌", 0)
                evaluation = {"total": luck(n, bk, md), "bookmarks": luck_single(n, bk, .04),
                              "medals": luck_single(n, md, .01)}
            try:
                with self.store.connection:
                    self.store.connection.execute(
                        "UPDATE runs SET ended_at=?,status=?,error=?,evaluation_json=? WHERE id=? AND status='running'",
                        (now(), status, reason or self.recording_error,
                         json.dumps(evaluation, ensure_ascii=False) if evaluation else None, self.id))
                self.finished = True
            except sqlite3.Error as error:
                self.log("[!] 最终记录写入失败: %s" % error)
            label = {"completed": "完成", "stopped": "停止", "failed": "失败"}.get(status, status)
            self.log("[record] 本局结束: %s%s" % (label, " · " + reason if reason else ""))
            if status == 'failed' and self.mode in ('real', 'dry_run') and 'terminal' not in self._incident_paths:
                self.incident('terminal', stats or {}, [],
                    dict(severity='terminal', page='unavailable',
                         outcome=dict(status=status, reason=reason or self.recording_error),
                         screenshot_note='任务结束时没有可用现场，详细经过见文字日志'),
                    terminal=True)

    def incident(self, tag, stats, frames, context, update=False, terminal=False):
        previous = self._incident_paths.get(tag)
        if previous is not None and not update:
            return None
        if not terminal and previous is None and len(self._warning_incident_tags) >= 3:
            return None
        destination = previous or self.diagnostic_dir / (datetime.now().strftime("%H%M%S-%f") + "-" + tag)
        try:
            result = save_incident(destination, tag, stats, frames,
                                   dict(context, run_id=self.id, recent_logs=list(self.recent)))
            self.incident_tags.add(tag)
            self._incident_paths[tag] = destination
            if not terminal:
                self._warning_incident_tags.add(tag)
            return result
        except OSError as error:
            self.log("[!] 异常记录保存失败: %s" % error)
            return None


def save_incident(destination, tag, stats, frames, context):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    try:
        old_images = json.loads((destination / 'context.json').read_text(encoding='utf-8')).get('images', [])
    except (OSError, ValueError):
        old_images = []
    images = []
    seen = set()
    for role, image, captured_at in frames:
        if image is None or id(image) in seen:
            continue
        seen.add(id(image))
        temporary = destination / (role + '.png.tmp')
        image.save(temporary, format='PNG')
        temporary.replace(destination / (role + '.png'))
        images.append({"file": role + ".png", "captured_at": captured_at})
    report = dict(context, created_at=now(), tag=tag, stats=stats, images=images,
                  screenshot_unavailable=not images)
    temporary = destination / 'context.json.tmp'
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(destination / 'context.json')
    current = {image['file'] for image in images}
    for image in old_images:
        name = image.get('file', '')
        if name and Path(name).name == name and name.endswith('.png') and name not in current:
            try:
                (destination / name).unlink()
            except OSError:
                pass
    return destination
