# -*- coding: utf-8 -*-
"""
gui.py —— e7 刷书签助手 (CustomTkinter 图形界面)

架构:
    worker 线程跑 BookmarkBot.run() / dry-run 自检;
    日志与结果经 queue 推送, UI 侧 after() 轮询刷新 (线程安全)。
    停止 = bot.request_stop() 协作式停止, 等当前动作完成后正常结算。

打包: pyinstaller gui/E7BookmarkBot.spec (onedir + windowed, console 隐藏, 日志全在 UI)。
"""

import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import customtkinter as ctk

from bot import paths
from bot.bot import BookmarkBot
from bot.device import Device, GAME_PKG

APP_TITLE = "e7 刷书签助手"
VERSION = "v2.1.0"
PRESETS = [20, 100, 500]

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("dark-blue")

# ---- 色板 (深色游戏风: 低饱和背景 + 高亮强调色) ----
C_BG      = "#FFFFFF"    # 窗口底 (白)
C_PANEL   = "#F7F8FA"    # 面板 (极浅灰)
C_CARD    = "#FFFFFF"    # 卡片 (白, 靠细边框区分)
C_LINE    = "#E4E8EF"    # 分隔线/描边
C_INPUT   = "#FBFCFE"    # 输入框/日志底
C_ACCENT  = "#1E9FE8"    # 主强调 (青蓝)
C_ACCENTH = "#168BD1"    # 主强调 hover
C_GOLD    = "#F59E0B"    # 书签/奖牌数字 (琥珀)
C_OK      = "#21A65A"
C_WARN    = "#D98E04"
C_ERR     = "#D64553"
C_TEXT    = "#232833"
C_DIM     = "#7C8494"


def _shadow_wrap(parent, width=None):
    """柔和阴影容器: 返回 (outer, inner)。内容放 inner, outer 露出的底/右 2px 即阴影。"""
    outer = ctk.CTkFrame(parent, fg_color="#E7EBF1", corner_radius=8)
    inner = ctk.CTkFrame(outer, fg_color=C_PANEL, corner_radius=8)
    inner.pack(fill="both", expand=True, padx=(0, 2), pady=(0, 2))
    if width:
        inner.configure(width=width)
        inner.grid_propagate(False)
    return outer, inner


def _chip(parent, text, color):
    """状态药丸: 圆点 + 文本。返回 frame (子控件: [0]=圆点 [1]=文本)。"""
    f = ctk.CTkFrame(parent, fg_color=C_CARD, corner_radius=8,
                     border_width=1, border_color=C_LINE)
    dot = ctk.CTkLabel(f, text="●", text_color=color, font=ctk.CTkFont(size=12))
    dot.pack(side="left", padx=(12, 4), pady=5)
    lbl = ctk.CTkLabel(f, text=text, text_color=C_TEXT, font=ctk.CTkFont(size=12))
    lbl.pack(side="left", padx=(0, 12))
    return f


class ConfirmDialog(ctk.CTkToplevel):
    """消耗确认 (替代控制台 Y/n)。"""

    def __init__(self, master, text):
        super().__init__(master, fg_color=C_PANEL)
        self.title("确认开始")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.update_idletasks()
        mx, my = master.winfo_rootx(), master.winfo_rooty()
        mw, mh = master.winfo_width(), master.winfo_height()
        self.geometry("430x210+%d+%d" % (mx + max(0, (mw - 430) // 2),
                                         my + max(0, (mh - 210) // 2)))
        self.result = False
        ctk.CTkLabel(self, text="确认开始?", font=ctk.CTkFont(size=17, weight="bold"),
                     text_color=C_TEXT).pack(pady=(20, 4))
        ctk.CTkLabel(self, text=text, justify="left", text_color=C_DIM,
                     font=ctk.CTkFont(size=13)).pack(padx=28, pady=4)
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(pady=18)
        ctk.CTkButton(row, text="取消", width=130, height=36, corner_radius=6,
                      fg_color="#EEF1F5", hover_color="#E3E8EE", text_color=C_TEXT,
                      command=self._cancel).pack(side="left", padx=8)
        ctk.CTkButton(row, text="确认开始", width=150, height=36, corner_radius=6,
                      fg_color=C_ACCENT, hover_color=C_ACCENTH,
                      command=self._ok).pack(side="left", padx=8)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.grab_set()
        self.wait_window()

    def _ok(self):
        self.result = True
        self.destroy()

    def _cancel(self):
        self.destroy()


class SettlementDialog(ctk.CTkToplevel):
    """结算弹窗 (正常结束 / 手动停止共用)。"""

    def __init__(self, master, s, stopped=False):
        super().__init__(master, fg_color=C_PANEL)
        self.title("结算")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.update_idletasks()
        mx, my = master.winfo_rootx(), master.winfo_rooty()
        mw, mh = master.winfo_width(), master.winfo_height()
        self.geometry("470x410+%d+%d" % (mx + max(0, (mw - 470) // 2),
                                         my + max(0, (mh - 410) // 2)))
        head = "已停止 — 结算" if stopped else "结算"
        ctk.CTkLabel(self, text=head, font=ctk.CTkFont(size=19, weight="bold"),
                     text_color=C_GOLD if stopped else C_TEXT).pack(pady=(18, 10))
        box = ctk.CTkFrame(self, fg_color=C_CARD, corner_radius=8,
                           border_width=1, border_color=C_LINE)
        box.pack(padx=22, fill="both", expand=True)
        n = s.get("refreshes", 0)
        rows = [("刷取次数", "%d 次" % n, C_TEXT),
                ("天空石消耗", "%d" % s.get("spent_diamond", 0), C_TEXT)]
        for label, key, exp in (("誓约书签", "mul_誓约书签", 4.0),
                                ("神秘奖牌", "mul_神秘奖牌", 1.0)):
            c = s.get("found", {}).get(key, 0)
            prob = ("实测 %.2f%%  期望 %.0f%%" % (c * 100.0 / n, exp)) if n and c else \
                   ("实测 0.00%%  期望 %.0f%%" % exp) if n else "-"
            rows.append((label, "%d 组   %s" % (c, prob), C_GOLD))
        rows += [("金币消耗", "-%d" % s.get("spent_gold", 0), C_TEXT),
                 ("运行时长", "%.1f 分钟" % s.get("minutes", 0), C_TEXT)]
        for k, v, col in rows:
            row = ctk.CTkFrame(box, fg_color="transparent")
            row.pack(fill="x", padx=18, pady=4)
            ctk.CTkLabel(row, text=k, text_color=C_DIM, anchor="w",
                         font=ctk.CTkFont(size=13)).pack(side="left")
            ctk.CTkLabel(row, text=v, anchor="e", text_color=col,
                         font=ctk.CTkFont(size=13, weight="bold")).pack(side="right")
        ctk.CTkButton(self, text="关闭", width=150, height=36, corner_radius=6,
                      fg_color=C_ACCENT, hover_color=C_ACCENTH,
                      command=self.destroy).pack(pady=14)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("%s  %s" % (APP_TITLE, VERSION))
        self.geometry("1000x720")
        self.minsize(900, 640)
        self.configure(fg_color=C_BG)
        self.tk_setPalette("#EAEDEF")   # 恢复窗口时底层 Tk 黑底闪现 → 调亮
        try:
            ico = paths.resource_root() / "gui" / "icon.ico"
            if not ico.exists():
                ico = paths.resource_root() / "icon.ico"
            if ico.exists():
                self.iconbitmap(str(ico))
        except Exception:
            pass

        self.q = queue.Queue()
        self.bot = None
        self.worker = None
        self._stopped_by_user = False

        self._build_ui()
        self.bind("<Map>", self._on_map)
        self.after(120, self._poll_queue)
        self.after(200, self._check_env_bg)

    # ------------------------------------------------------------ UI 构建

    def _build_ui(self):
        f_title = ctk.CTkFont(size=21, weight="bold")
        f_sub = ctk.CTkFont(size=12)
        f_sec = ctk.CTkFont(size=12, weight="bold")
        f_big = ctk.CTkFont(size=24, weight="bold")
        f_small = ctk.CTkFont(size=12)

        # ---- 头部: 标题 + 状态药丸 ----
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=24, pady=(18, 8))
        ctk.CTkLabel(header, text=APP_TITLE, font=f_title, text_color=C_TEXT).pack(side="left")
        ctk.CTkLabel(header, text=VERSION, font=f_sub, text_color=C_DIM).pack(side="left", padx=(10, 0), pady=(6, 0))

        chips = ctk.CTkFrame(header, fg_color="transparent")
        chips.pack(side="right")
        self._chip_emu = _chip(chips, "模拟器", C_DIM)
        self._chip_emu.pack(side="left", padx=4)
        self._chip_game = _chip(chips, "游戏", C_DIM)
        self._chip_game.pack(side="left", padx=4)
        self._chip_run = _chip(chips, "待机", C_DIM)
        self._chip_run.pack(side="left", padx=4)

        ctk.CTkFrame(self, fg_color=C_LINE, height=1).pack(fill="x", padx=24)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=10)
        body.grid_columnconfigure(0, weight=0)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        # ---- 左: 控制面板 ----
        left_o, left = _shadow_wrap(body, width=320)
        left_o.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        self.left_panel = left

        ctk.CTkLabel(left, text="刷  取", font=f_sec, text_color=C_DIM,
                     anchor="w").pack(fill="x", padx=22, pady=(20, 8))

        row1 = ctk.CTkFrame(left, fg_color="transparent")
        row1.pack(fill="x", padx=18)
        self.btn_presets = []
        for n in PRESETS:
            b = ctk.CTkButton(row1, text="%d" % n, height=44, corner_radius=6,
                              font=ctk.CTkFont(size=15, weight="bold"),
                              fg_color=C_CARD, hover_color=C_ACCENT,
                              border_width=1, border_color=C_LINE,
                              text_color=C_TEXT, state="disabled", cursor="hand2",
                              command=lambda n=n: self._start_run(n))
            b.pack(side="left", padx=3, expand=True, fill="x")
            self.btn_presets.append(b)
        ctk.CTkLabel(left, text="预设次数 (20 / 100 / 500)", font=f_sub,
                     text_color=C_DIM, anchor="w").pack(fill="x", padx=20, pady=(4, 0))

        row2 = ctk.CTkFrame(left, fg_color="transparent")
        row2.pack(fill="x", padx=18, pady=(12, 0))
        self.ent_count = ctk.CTkEntry(row2, width=118, height=44, corner_radius=6,
                                      fg_color=C_INPUT, border_color=C_LINE,
                                      placeholder_text="自定义")
        self.ent_count.pack(side="left", padx=(0, 8))
        self.btn_start = ctk.CTkButton(row2, text="开 始", width=120, height=44,
                                       corner_radius=6, font=ctk.CTkFont(size=15, weight="bold"),
                                       fg_color=C_ACCENT, hover_color=C_ACCENTH,
                                       state="disabled", cursor="hand2",
                                       command=self._start_custom)
        self.btn_start.pack(side="left", expand=True, fill="x")

        ctk.CTkLabel(left, text="调  试", font=f_sec, text_color=C_DIM,
                     anchor="w").pack(fill="x", padx=22, pady=(18, 8))
        row3 = ctk.CTkFrame(left, fg_color="transparent")
        row3.pack(fill="x", padx=18)
        self.btn_dry = ctk.CTkButton(row3, text="识别自检 (dry-run)", height=38,
                                     corner_radius=6, fg_color=C_CARD, hover_color=C_ACCENT,
                                     border_width=1, border_color=C_LINE, text_color=C_TEXT,
                                     state="disabled", cursor="hand2", command=self._start_dry)
        self.btn_dry.pack(side="left", expand=True, fill="x", padx=(0, 8))
        self.btn_stop = ctk.CTkButton(row3, text="停 止", height=38, width=92,
                                      corner_radius=6, fg_color="#FDECEE",
                                      hover_color="#F9DCDF", border_width=1,
                                      border_color="#F2C4C9", text_color=C_ERR,
                                      state="disabled", cursor="hand2", command=self._stop)
        self.btn_stop.pack(side="left")

        self.var_ref = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(left, text="计数友情信物 (购买→取消)", variable=self.var_ref,
                      font=f_small, progress_color=C_ACCENT,
                      text_color=C_DIM).pack(anchor="w", padx=20, pady=(14, 0))

        bottom = ctk.CTkFrame(left, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=18, pady=16)
        ctk.CTkButton(bottom, text="打开日志文件夹", height=32, corner_radius=6,
                      fg_color="transparent", hover_color=C_CARD,
                      border_width=1, border_color=C_LINE, text_color=C_DIM,
                      cursor="hand2", command=self._open_logs).pack(fill="x")

        # ---- 右: 统计 ----
        right_o, right = _shadow_wrap(body)
        right_o.grid(row=0, column=1, sticky="nsew")
        self.right_panel = right
        ctk.CTkLabel(right, text="实时统计", font=f_sec, text_color=C_DIM,
                     anchor="w").pack(fill="x", padx=22, pady=(20, 8))
        grid = ctk.CTkFrame(right, fg_color="transparent")
        grid.pack(fill="both", expand=True, padx=16, pady=(4, 16))
        self._stat_vars = {}

        def card(r, c, key, unit="", color=None):
            outer, cell = _shadow_wrap(grid)
            outer.grid(row=r, column=c, sticky="nsew", padx=6, pady=6)
            grid.grid_rowconfigure(r, weight=1)
            grid.grid_columnconfigure(c, weight=1)
            cell.configure(fg_color=C_CARD, border_width=1, border_color=C_LINE)
            ctk.CTkLabel(cell, text=key, font=f_small, text_color=C_DIM,
                         anchor="w").pack(anchor="w", padx=16, pady=(10, 0))
            var = ctk.StringVar(value=unit)
            ctk.CTkLabel(cell, textvariable=var, font=f_big,
                         text_color=color or C_TEXT, anchor="w").pack(anchor="w", padx=16, pady=(0, 10))
            self._stat_vars[key] = var

            def _enter(_e):
                cell.configure(fg_color="#FBFDFF", border_color="#9CCCF2")

            def _leave(_e):
                cell.configure(fg_color=C_CARD, border_color=C_LINE)

            for w in (cell,) + tuple(cell.winfo_children()):
                w.bind("<Enter>", _enter)
                w.bind("<Leave>", _leave)

        card(0, 0, "刷取次数", "0", C_ACCENT)
        card(0, 1, "天空石", "-0")
        card(1, 0, "誓约书签", "0 组", C_GOLD)
        card(1, 1, "神秘奖牌", "0 组", C_GOLD)
        card(2, 0, "金币消耗", "-0")
        card(2, 1, "运行时长", "0.0 分钟")

        # ---- 底: 日志 ----
        logf_o, logf = _shadow_wrap(self)
        logf_o.pack(fill="both", padx=24, pady=(6, 20))
        self.log_panel = logf
        top = ctk.CTkFrame(logf, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=(10, 0))
        ctk.CTkLabel(top, text="日  志", font=f_sec, text_color=C_DIM).pack(side="left")
        ctk.CTkButton(top, text="清空", width=56, height=24, corner_radius=8,
                      fg_color="transparent", hover_color=C_CARD, border_width=1,
                      border_color=C_LINE, text_color=C_DIM, cursor="hand2",
                      command=lambda: self.txt_log.delete("1.0", "end")).pack(side="right")
        self.txt_log = ctk.CTkTextbox(logf, height=190, corner_radius=6,
                                      font=ctk.CTkFont(family="Consolas", size=12),
                                      fg_color=C_INPUT, wrap="none")
        self.txt_log.pack(fill="both", expand=True, padx=14, pady=(6, 14))
        self.txt_log.configure(state="disabled")
        # 彩色日志: 按前缀打 tag
        tb = self.txt_log._textbox
        tb.tag_config("err", foreground=C_ERR)
        tb.tag_config("warn", foreground=C_WARN)
        tb.tag_config("ok", foreground=C_OK)
        tb.tag_config("gold", foreground=C_GOLD)
        tb.tag_config("dim", foreground=C_DIM)

    def _on_map(self, event):
        """最小化恢复: CTk 各部件逐个重绘会闪黑/逐块加载 (Windows/Tk 已知现象)。
        Map 事件后强制整窗一次性重绘, 把逐块加载压成一次。"""
        if event.widget is self:
            self.after(10, self._redraw)

    def _redraw(self):
        try:
            self.update_idletasks()
            for p in (self.left_panel, self.right_panel, self.log_panel):
                p.configure(fg_color=C_PANEL)
            self.update()
        except Exception:
            pass

    # ------------------------------------------------------------ 工具

    def _log(self, line):
        self.q.put(("log", line))

    def _append_log(self, line):
        tag = None
        if line.startswith("[X]") or "Traceback" in line:
            tag = "err"
        elif line.startswith("[!]") or "失败" in line:
            tag = "warn"
        elif line.startswith("[ok]") or "✓" in line:
            tag = "ok"
        elif line.startswith("★") or "已购买" in line or "结算" in line:
            tag = "gold"
        elif line.startswith("[stop]") or line.startswith("─") or line.startswith("="):
            tag = "dim"
        self.txt_log.configure(state="normal")
        self.txt_log.insert("end", time.strftime("[%H:%M:%S] ") + line + "\n", tag)
        self.txt_log.see("end")
        self.txt_log.configure(state="disabled")

    def _open_logs(self):
        import subprocess
        subprocess.Popen(["explorer", str(paths.data_dir())])

    def _set_running(self, running):
        state = "disabled" if running else "normal"
        for b in self.btn_presets:
            b.configure(state=state)
        self.btn_start.configure(state=state)
        self.btn_dry.configure(state=state)
        self.btn_stop.configure(state="normal" if running else "disabled")

    def _set_run_chip(self, text, state="idle"):
        """state: idle(灰) / run(绿) / warn(黄) / err(红)"""
        color = {"idle": C_DIM, "run": C_OK, "warn": C_WARN, "err": C_ERR}[state]
        f = self._chip_run
        f.winfo_children()[0].configure(text_color=color)
        f.winfo_children()[1].configure(text=text)

    # ------------------------------------------------------------ 启动/停止

    def _start_custom(self):
        raw = self.ent_count.get().strip()
        if not (raw.isdigit() and int(raw) > 0):
            self._append_log("[!] 请输入有效的刷取次数")
            return
        self._start_run(int(raw))

    def _start_run(self, count):
        est = "预计消耗: 天空石 -%d (刷新) + 誓约书签/奖牌的金币" % (count * 3)
        dlg = ConfirmDialog(self, "将刷取 %d 次\n%s" % (count, est))
        if not dlg.result:
            self._append_log("[ ] 已取消")
            return
        self._spawn(count, dry_run=False)

    def _start_dry(self):
        self._spawn(0, dry_run=True)

    def _spawn(self, count, dry_run):
        self._set_running(True)
        self._stopped_by_user = False
        self._set_run_chip("运行中", "run")
        t = threading.Thread(target=self._worker, args=(count, dry_run), daemon=True)
        t.start()
        self.worker = t

    def _stop(self):
        if self.bot is not None:
            self._stopped_by_user = True
            self.bot.request_stop()
            self._set_run_chip("停止中 ...", "warn")
            self._append_log("[stop] 停止请求已发出, 等当前动作完成后结算 ...")

    # ------------------------------------------------------------ worker

    def _worker(self, count, dry_run):
        try:
            dev = Device(index=0, log=self._log)
            if not dev.is_running():
                self._log("[X] 模拟器未启动, 请先打开 MuMu")
                self.q.put(("done", None))
                return
            if not dev.connect():
                self._log("[X] adb 连接失败")
                self.q.put(("done", None))
                return
            cfg = {"dry_run": dry_run,
                   "ref_enabled": self.var_ref.get(),
                   "max_refresh": max(1, count)}
            bot = BookmarkBot(dev, str(paths.points_file()), cfg=cfg, log=self._log)
            self.bot = bot

            if dry_run:
                self._log("=" * 56)
                self._log("DRY-RUN 自检: 只验证识别链路, 不真买不刷新")
                if not bot.ensure_ready():
                    self._log("[X] 无法进入秘密商店")
                    self.q.put(("done", None))
                    return
                bot.snap("gui_dryrun")
                region = bot.p["region"]["商店_找色搜索区"]
                for t in bot.cfg["targets"]:
                    hits = bot.v.find_all(t, region=region)
                    if hits:
                        for h in hits:
                            btn = bot._locate_button(h[1])
                            self._log("     发现 %-14s @%s  按钮%s 可买=%s" %
                                      (t, h, btn, bot._button_available(*btn) if btn else False))
                    else:
                        self._log("     %-14s 未检出" % t)
                self._log("[ok] dry-run 完成, 未发生任何购买/刷新")
                self.q.put(("done", None))
                return

            bot.run()
            self.q.put(("done", bot.stats.as_dict()))
        except Exception as e:                      # worker 线程兜底, 防静默死亡
            self._log("[X] 运行异常: %r" % e)
            self.q.put(("done", None))
        finally:
            self.bot = None

    # ------------------------------------------------------------ 轮询刷新

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "done":
                    self._on_done(payload)
                elif kind == "env":
                    self._apply_env(payload)
        except queue.Empty:
            pass

        bot = self.bot
        if bot is not None:
            s = bot.stats
            self._stat_vars["刷取次数"].set(str(s.refreshes))
            self._stat_vars["天空石"].set("-%d" % s.spent_diamond)
            self._stat_vars["誓约书签"].set("%d 组" % s.found.get("mul_誓约书签", 0))
            self._stat_vars["神秘奖牌"].set("%d 组" % s.found.get("mul_神秘奖牌", 0))
            self._stat_vars["金币消耗"].set("-%d" % s.spent_gold)
            self._stat_vars["运行时长"].set("%.1f 分钟" % ((time.time() - s.t0) / 60))
        self.after(120, self._poll_queue)

    def _on_done(self, stats_dict):
        self._set_running(False)
        if self._stopped_by_user:
            self._set_run_chip("已停止", "warn")
        elif stats_dict is None:
            self._set_run_chip("待机", "idle")
        else:
            self._set_run_chip("已完成", "ok")
        if stats_dict:
            SettlementDialog(self, stats_dict, stopped=self._stopped_by_user)
            self._append_log("─" * 48)
            self._append_log("运行结束: 刷 %d 次, 誓约 %d 组, 奖牌 %d 组" %
                             (stats_dict.get("refreshes", 0),
                              stats_dict.get("found", {}).get("mul_誓约书签", 0),
                              stats_dict.get("found", {}).get("mul_神秘奖牌", 0)))

    # ------------------------------------------------------------ 环境检测

    def _check_env_bg(self):
        threading.Thread(target=self._check_env, daemon=True).start()

    def _check_env(self):
        emu, game = False, False
        try:
            dev = Device(index=0, log=lambda *_: None)
            emu = dev.is_running() and dev.connect()
            if emu:
                focus = dev.foreground_package() or ""
                game = GAME_PKG in focus
        except Exception as e:
            self._log("[env] 环境检测失败: %r" % e)
        self.q.put(("env", (emu, game)))

    def _apply_env(self, emu_game):
        emu, game = emu_game

        def upd(chip, ok, txt_ok, txt_bad):
            chip.winfo_children()[0].configure(text_color=C_OK if ok else C_ERR)
            chip.winfo_children()[1].configure(text=txt_ok if ok else txt_bad)

        upd(self._chip_emu, emu, "模拟器", "模拟器离线")
        upd(self._chip_game, game, "游戏", "游戏未在前台")
        if emu and game:
            for b in self.btn_presets:
                b.configure(state="normal")
            self.btn_start.configure(state="normal")
        self._append_log("─" * 48)
        self._append_log("%s  就绪。建议: 关闭「大厅观赏模式」, 大厅壁纸保持咖啡馆主题" % APP_TITLE)


def selftest():
    """打包产物自检: 构建全部 UI 组件 + 资源文件加载验证, 结果写入 selftest_ok.txt。"""
    from bot.vision import load_points
    p = load_points(str(paths.points_file()))
    assert "xy" in p and "mul" in p and "region" in p, "点数字典加载不完整"
    tpl = paths.templates_dir()
    need = ["bookmark.png", "medal.png", "friend.png", "lobby.png", "disconnect.png"]
    missing = [n for n in need if not (tpl / n).exists()]
    assert not missing, "模板缺失: %s" % missing

    app = App()
    app.after(1500, app.destroy)
    app.mainloop()
    out = paths.app_root() / "selftest_ok.txt"
    out.write_text("ok %s  (points+templates 资源验证通过)"
                   % time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
    return 0


def main():
    if "--selftest" in sys.argv:
        return selftest()
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
