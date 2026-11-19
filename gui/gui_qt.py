# -*- coding: utf-8 -*-
"""
gui_qt.py —— e7 刷书签助手 (PySide6 版)

设计语言: 清新浅色 —— 轻底色、留白与柔和分区, 青蓝强调色, 短暂交互动画。
架构:
    worker 线程跑 BookmarkBot.run() / dry-run 自检;
    日志/结果经 Qt Signal 跨线程推送 (队列连接, 线程安全);
    停止 = bot.request_stop() 协作式停止, 等当前动作完成后正常结算。

打包: pyinstaller gui/E7BookmarkBot.spec (onedir + windowed)。
"""

import json
import html
import weakref
import math
import queue
import sys
import threading
import time
import traceback
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_SELFTEST_LOG = None
if "--selftest" in sys.argv:
    import faulthandler
    test_root = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else ROOT
    _SELFTEST_LOG = (test_root / "selftest_dbg.txt").open("w", encoding="utf-8")
    _SELFTEST_LOG.write("Starting selftest imports\n")
    _SELFTEST_LOG.flush()
    faulthandler.enable(file=_SELFTEST_LOG)
    faulthandler.dump_traceback_later(10, repeat=True, file=_SELFTEST_LOG)


def _selftest_log(message):
    if _SELFTEST_LOG is not None:
        _SELFTEST_LOG.write(message + "\n")
        _SELFTEST_LOG.flush()


from PySide6 import QtCore, QtGui, QtWidgets
_selftest_log("Qt imports ready")

from pathlib import Path

from bot import paths
from bot.bot import BookmarkBot, BotStopped, SKYSTONE_SHORTAGE_MESSAGE
from bot.device import Device, GAME_PKG
from bot.mumu import MuMuError, find_mumu, list_instances, normalize_mumu_path
from bot.luck import luck, luck_single, fmt_pct
from bot.records import APP_VERSION, open_store
from bot.history import record_evaluation, record_stats, record_status
from bot.items import FRIEND_TARGET, FRIEND_AMOUNT, FRIEND_PRICE, FRIEND_EXPECTED_RATE
_selftest_log("Bot imports ready")

APP_TITLE = "e7 刷书签助手"
VERSION = APP_VERSION
PRESETS = [20, 100, 500]

# 期望概率 (国服秘密商店)
EXP_BOOKMARK = 4.0      # 誓约书签: 每刷 1 次期望 0.04 抽
EXP_MEDAL = 1.0         # 神秘奖牌: 每刷 1 次期望 0.01 抽
PER_BOOKMARK = 5        # 1 抽誓约书签 = 5 个
PER_MEDAL = 50          # 1 抽神秘奖牌 = 50 个
PRICE_BOOKMARK = 184000
PRICE_MEDAL = 280000

# ---- 色板 (清新浅色) ----
C_ACCENT  = "#1E9FE8"
C_ACCENTH = "#168BD1"
C_GOLD    = "#E8940F"
C_OK      = "#21A65A"
C_WARN    = "#D98E04"
C_ERR     = "#D64553"
C_TEXT    = "#232833"
C_DIM     = "#7C8494"
C_LINE    = "#E4E8EF"

# 说明集中管理，完整界面、简洁模式与结算共用。
HELP = {
    "运势": ("运势百分位如何评价", "<b>越高越欧</b>：比较同样刷数下的理论结果，"
             "低于本局的概率加上同分概率的一半，得到百分位。<br><br>"
             "综合评价先按样本量和正常波动修正书签、奖牌，再重新排名；"
             "短局降低奖牌影响，长期两项趋于平衡。综合百分位可能高于或低于两个单项。<br><br>"
             "基准为每刷书签 4%、奖牌 1%，按两项独立的模型计算。"
             "25 刷前不评级，25～49 刷提示样本较少；显示值取整到 1%～99%。<br><br>"
             "可在「设置 → 运势显示百分比」中开启数字显示。"),
}

# 简单机制直接悬浮在原控件上阅读，不增加说明图标。
HOVER_HELP = {
    "产出率": "<qt>比例 = 本局购买抽数 ÷ 刷新次数；起始列表也可能出货，短局比例可能偏高。</qt>",
    "进度": "<qt>计入付费与免费刷新；达到目标后会扫描最后一次刷出的列表。</qt>",
    "启动简洁": "<qt>下次启动时显示待机小窗，不自动刷取；首次引导优先，可随时展开。</qt>",
    "自动简洁": "<qt>开始刷取时自动切到小窗；识别自检不切换。</qt>",
    "快速刷取": "<qt>默认开启，提前识别以减少等待。游戏响应慢时会继续等待与核对；关闭后使用普通模式，适合兼容排查。</qt>",
    "友情点数": "<qt>用更常见的友情点数检查识图与弹窗流程：点击购买、弹窗出现后取消，成功后计数，不实际购买。开启购买友情点数时，本局跳过这项调试验证。</qt>",
    "购买友情点数": ("<qt>同时购买商店中的友情点数，每份 50 点、18,000 金币。勾选后按每页约 %g%% 计入预计金币；单独统计获得数量，不参与运势评价。</qt>" %
                   (FRIEND_EXPECTED_RATE * 100)),
    "运势百分比": "<qt>在运行界面的运势称号旁显示百分位，越高越欧；不是下一刷的出货率，不改变评价。</qt>",
    "识别自检": "<qt>进入秘密商店并检查当前画面的书签、奖牌和购买按钮，将结果写入日志；不购买、不刷新，进入商店时可能点击导航。</qt>",
}

QSS = """
QWidget { font-family: "Microsoft YaHei UI"; color: #232833; }
QWidget#root { background: #FFFFFF; }
QWidget#compactRoot, QDialog { background: #FFFFFF; }
QFrame#statsSurface, QWidget#controlPanel, QFrame#logPanel {
    background: transparent; border: none;
}
QLabel#title { font-size: 21px; font-weight: 600; color: #1A1F2B; }
QLabel#dim   { font-size: 11px; color: #7C8494; }
QLabel#version { font-size: 10px; color: #7C8494; background: #EAF0F7; border-radius: 5px; padding: 3px 6px; }
QLabel#sec   { font-size: 13px; font-weight: 600; color: #3A4150; }
QLabel#statKey { font-size: 12px; color: #7C8494; }
QLabel#statVal { font-size: 24px; font-weight: 600; color: #232833; }
QLabel#statValAccent { font-size: 24px; font-weight: 600; color: #1E9FE8; }
QLabel#statValGold { font-size: 24px; font-weight: 600; color: #E8940F; }
QLabel#chip { font-size: 11px; font-weight: 600; }
QLabel#compactChip { font-size: 10px; font-weight: 600; }

QPushButton#accent {
    background: #1E9FE8; color: white; border: none;
    border-radius: 8px; font-size: 14px; font-weight: 600;
}
QPushButton#accent:pressed { background: #168BD1; }
QPushButton#accent:disabled { background: #C9DFF2; }

QPushButton#flat {
    background: #FFFFFF; border: 1px solid #DFE6F0; border-radius: 8px;
    color: #3A4150; font-size: 13px;
}
QPushButton#flat:pressed { background: #EAF5FC; border-color: #1E9FE8; }
QPushButton#flat:disabled { color: #B9BFCA; border-color: #EEF1F4; }

QPushButton#roundTool {
    background: #F8FAFD; border: 1px solid #E5EBF3; border-radius: 18px; padding: 0;
}
QPushButton#roundTool:pressed { background: #EAF5FC; border-color: #A9D7F0; }
QPushButton#historyNav {
    background: transparent; border: none; border-radius: 24px; padding: 0;
}
QPushButton#historyNav:pressed { background: #EAF5FC; }

QPushButton#danger {
    background: #FFF3F4; border: 1px solid #F2C4C9; border-radius: 8px;
    color: #D64553; font-size: 13px; font-weight: 600;
}
QPushButton#danger:pressed { background: #FBE4E6; }
QPushButton#danger:disabled { color: #E8B9BE; border-color: #F6E2E4; background: #FCF7F8; }

QPushButton#ghost {
    background: transparent; border: none; border-radius: 8px;
    color: #7C8494; font-size: 12px;
}
QPushButton#ghost:pressed { background: #EAF0F7; color: #232833; }
QPushButton:focus { border: 1px solid #1E9FE8; }

QLineEdit {
    background: #F8FAFD; border: 1px solid #DFE6F0; border-radius: 8px;
    padding: 6px 10px; font-size: 13px; color: #232833;
}
QLineEdit:focus { border-color: #1E9FE8; }

QCheckBox { font-size: 12px; color: #7C8494; spacing: 6px; }
QCheckBox::indicator { width: 15px; height: 15px; border: 1px solid #C9D0DA; border-radius: 4px; background: white; }
QCheckBox::indicator:checked { background: #1E9FE8; border-color: #1E9FE8; }

QPlainTextEdit#log {
    background: #F9FBFD; border: 1px solid #E8EEF5; border-radius: 6px; padding: 8px;
    font-size: 12px; color: #3A4150; selection-background-color: #DCEFFC;
}
QPlainTextEdit#compactLog { background: #F7F9FC; border: none; border-radius: 8px; padding: 4px; font-size: 11px; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px 0; }
QScrollBar::handle:vertical { background: #CFD8E5; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #AEBCCD; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip { background:#FFFFFF; color:#34465A; border:1px solid #DCE5F0;
    border-radius:8px; padding:12px; font-size:12px; }
"""


class FeedbackButton(QtWidgets.QPushButton):
    """局部悬停动画; 不移动控件、不重建窗口, 禁用/隐藏时停止。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._hover = 0.0
        self._hover_anim = QtCore.QPropertyAnimation(self, b"hoverAmount", self)
        self._hover_anim.setDuration(160)
        self._hover_anim.setEasingCurve(QtCore.QEasingCurve.OutCubic)

    @QtCore.Property(float)
    def hoverAmount(self):
        return self._hover

    @hoverAmount.setter
    def hoverAmount(self, value):
        self._hover = value
        self.update()

    def _animate_hover(self, value):
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(value)
        self._hover_anim.start()

    def enterEvent(self, event):
        if self.isEnabled():
            self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def changeEvent(self, event):
        if event.type() == QtCore.QEvent.EnabledChange and not self.isEnabled():
            self._hover_anim.stop()
            self.hoverAmount = 0.0
        super().changeEvent(event)

    def hideEvent(self, event):
        self._hover_anim.stop()
        self.hoverAmount = 0.0
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isEnabled() or self._hover <= 0:
            return
        color = QtGui.QColor("#FFFFFF" if self.objectName() == "accent" else
                             C_ERR if self.objectName() == "danger" else C_ACCENT)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        color.setAlpha(int(16 * self._hover))
        painter.setBrush(color)
        color.setAlpha(int(110 * self._hover))
        painter.setPen(QtGui.QPen(color, 1))
        radius = self.height() / 2 if self.property("circular") else 8
        painter.drawRoundedRect(QtCore.QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)


class RoundIconButton(FeedbackButton):
    """统一圆形导航按钮，文字说明交给悬浮提示和无障碍名称。"""

    def __init__(self, icon, label):
        super().__init__()
        self.setObjectName("roundTool")
        self.setProperty("circular", True)
        self.setFixedSize(36, 36)
        self.setIcon(icon)
        self.setIconSize(QtCore.QSize(20, 20))
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.setCursor(QtCore.Qt.PointingHandCursor)


class InfoButton(FeedbackButton):
    """Qt 绘制圈 i；悬浮、点击或键盘聚焦时均可阅读机制说明。"""

    def __init__(self, key):
        super().__init__()
        title, body = HELP[key]
        self.setFixedSize(18, 18)
        self.setCursor(QtCore.Qt.WhatsThisCursor)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setAccessibleName(title + "说明")
        self.setToolTip('<table width="350"><tr><td><b>%s</b><br><br>%s</td></tr></table>'
                        % (title, body))
        self.clicked.connect(self.show_help)

    def show_help(self):
        QtWidgets.QToolTip.showText(self.mapToGlobal(QtCore.QPoint(0, self.height() + 5)),
                                   self.toolTip(), self, self.rect(), 15000)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if event.reason() in (QtCore.Qt.TabFocusReason, QtCore.Qt.BacktabFocusReason):
            self.show_help()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        color = QtGui.QColor(C_ACCENT if self._hover > .05 or self.hasFocus() else "#9BA9BC")
        tint = QtGui.QColor(C_ACCENT)
        tint.setAlpha(int(18 * self._hover))
        painter.setBrush(tint)
        painter.setPen(QtGui.QPen(color, 1.1))
        painter.drawEllipse(QtCore.QRectF(2, 2, 14, 14))
        font = QtGui.QFont("Segoe UI", 9)
        font.setWeight(QtGui.QFont.DemiBold)
        painter.setFont(font)
        painter.drawText(self.rect(), QtCore.Qt.AlignCenter, "i")


class StatValueLabel(QtWidgets.QLabel):
    """新增产出时短暂高亮，数值不位移。"""

    def __init__(self, text):
        super().__init__(text)
        self._pulse = 0.0
        self._pulse_anim = QtCore.QPropertyAnimation(self, b"pulse", self)
        self._pulse_anim.setDuration(700)
        self._pulse_anim.setStartValue(0.0)
        self._pulse_anim.setKeyValueAt(.2, 1.0)
        self._pulse_anim.setEndValue(0.0)

    @QtCore.Property(float)
    def pulse(self):
        return self._pulse

    @pulse.setter
    def pulse(self, value):
        self._pulse = value
        self.update()

    def flash(self):
        if self.isVisible():
            self._pulse_anim.stop()
            self._pulse_anim.start()

    def hideEvent(self, event):
        self._pulse_anim.stop()
        self.pulse = 0.0
        super().hideEvent(event)

    def paintEvent(self, event):
        if self._pulse > 0:
            painter = QtGui.QPainter(self)
            painter.setRenderHint(QtGui.QPainter.Antialiasing)
            color = QtGui.QColor(C_GOLD)
            color.setAlpha(int(32 * self._pulse))
            painter.setBrush(color)
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(QtCore.QRectF(self.rect()), 6, 6)
            painter.end()
        super().paintEvent(event)


class LuckLabel(QtWidgets.QLabel):
    """极端称号的局部星芒/流光，20fps；隐藏时暂停，同档位不重新触发。"""

    def __init__(self, text, compact=False):
        super().__init__(text)
        self.setMinimumHeight(24 if compact else 32)
        self.setContentsMargins(0, 1, 0, 5)
        self._extreme = ""
        self._phase = 0.0
        self._epoch = time.monotonic()
        self._effect_timer = QtCore.QTimer(self)
        self._effect_timer.setInterval(50)
        self._effect_timer.timeout.connect(self._advance_effect)

    def set_extreme(self, tier):
        extreme = tier if tier in ("超级大欧皇", "超级大非酋") else ""
        if extreme == self._extreme:
            return
        self._extreme = extreme
        self._epoch = time.monotonic()
        self._phase = 0.0
        self._effect_timer.stop()
        if extreme and self.isVisible():
            self._effect_timer.start()
        self.update()

    def _advance_effect(self):
        if not self.isVisible():
            self._effect_timer.stop()
            return
        if not self.window().isMinimized():
            self._phase = ((time.monotonic() - self._epoch) / 2.8) % 1
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self._extreme:
            self._effect_timer.start()

    def hideEvent(self, event):
        self._effect_timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._extreme:
            return
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        gold = self._extreme == "超级大欧皇"
        color = QtGui.QColor("#D99813" if gold else "#9370DB")
        bounds = self.contentsRect()
        w, h = min(bounds.width(), self.fontMetrics().horizontalAdvance(self.text())), self.height()
        left = (bounds.right() - w + 1 if self.alignment() & QtCore.Qt.AlignRight else
                bounds.center().x() - w / 2 if self.alignment() & QtCore.Qt.AlignHCenter else bounds.left())
        x = left + (w + 36) * self._phase - 18
        color.setAlpha(60)
        painter.setPen(QtGui.QPen(color, 1))
        painter.drawLine(QtCore.QPointF(left, h - 2), QtCore.QPointF(left + w, h - 2))
        glow = QtGui.QLinearGradient(x - 24, 0, x + 24, 0)
        clear = QtGui.QColor(color)
        clear.setAlpha(0)
        color.setAlpha(170)
        glow.setColorAt(0, clear)
        glow.setColorAt(.5, color)
        glow.setColorAt(1, clear)
        painter.setPen(QtGui.QPen(QtGui.QBrush(glow), 2))
        painter.drawLine(QtCore.QPointF(left, h - 2), QtCore.QPointF(left + w, h - 2))
        for index, fraction in enumerate((.12, .5, .88)):
            wave = (1 + math.sin(self._phase * math.tau + index * 2)) / 2
            color.setAlpha(int(75 + wave * 150))
            painter.setPen(QtGui.QPen(color, 1))
            cx, cy = left + fraction * w, h - 4 - wave * 2
            if gold:
                size = 1.7 + wave * 1.6
                painter.drawLine(QtCore.QPointF(cx - size, cy), QtCore.QPointF(cx + size, cy))
                painter.drawLine(QtCore.QPointF(cx, cy - size), QtCore.QPointF(cx, cy + size))
            else:
                painter.drawArc(QtCore.QRectF(cx - 3, cy - 3, 6, 4), 15 * 16, 150 * 16)


class StatusChip(QtWidgets.QLabel):
    """状态文字即时更新, 颜色在 180ms 内过渡; 相同状态不重复启动动画。"""

    def __init__(self, text, compact=False):
        super().__init__("● " + text)
        self.setObjectName("compactChip" if compact else "chip")
        self.setContentsMargins(5 if compact else 8, 4, 5 if compact else 8, 4)
        self._color = QtGui.QColor(C_DIM)
        self._target_color = QtGui.QColor(C_DIM)
        self._color_anim = QtCore.QPropertyAnimation(self, b"statusColor", self)
        self._color_anim.setDuration(180)
        self.statusColor = self._color

    @QtCore.Property(QtGui.QColor)
    def statusColor(self):
        return self._color

    @statusColor.setter
    def statusColor(self, color):
        self._color = QtGui.QColor(color)
        self.update()

    def set_status(self, text, color):
        color = QtGui.QColor(color)
        if self.text() == "● " + text and self._target_color == color:
            return
        self.setText("● " + text)
        self._target_color = color
        self._color_anim.stop()
        if not self.isVisible():
            self.statusColor = color
            return
        self._color_anim.setStartValue(self._color)
        self._color_anim.setEndValue(color)
        self._color_anim.start()

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        tint = QtGui.QColor(self._color)
        tint.setAlpha(18)
        painter.setBrush(tint)
        painter.setPen(QtCore.Qt.NoPen)
        painter.drawRoundedRect(QtCore.QRectF(self.rect()), 7, 7)
        painter.setPen(self._color)
        painter.setFont(self.font())
        painter.drawText(self.contentsRect(), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, self.text())


class SmoothProgress(QtWidgets.QWidget):
    """轻量进度条; 只在进度变化时播放动画, 隐藏时直接同步最终值。"""

    def __init__(self, height=6):
        super().__init__()
        self.setFixedHeight(height)
        self._fraction = 0.0
        self._target = 0.0
        self._anim = QtCore.QPropertyAnimation(self, b"fraction", self)
        self._anim.setDuration(240)
        self._anim.setEasingCurve(QtCore.QEasingCurve.OutCubic)
        self.setAccessibleName("刷取进度")

    @QtCore.Property(float)
    def fraction(self):
        return self._fraction

    @fraction.setter
    def fraction(self, value):
        self._fraction = value
        self.update()

    def set_progress(self, count, target, animate=True):
        value = min(1.0, max(0.0, count / target)) if target > 0 else 0.0
        self.setAccessibleDescription("%d / %d 次" % (count, target))
        if value == self._target and animate:
            return
        self._target = value
        self._anim.stop()
        if not animate or not self.isVisible():
            self.fraction = value
            return
        self._anim.setStartValue(self._fraction)
        self._anim.setEndValue(value)
        self._anim.start()

    def hideEvent(self, event):
        self._anim.stop()
        self.fraction = self._target
        super().hideEvent(event)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        rect = QtCore.QRectF(self.rect())
        radius = self.height() / 2
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtGui.QColor("#EAF0F7"))
        painter.drawRoundedRect(rect, radius, radius)
        if self._fraction > 0:
            gradient = QtGui.QLinearGradient(0, 0, self.width(), 0)
            gradient.setColorAt(0, QtGui.QColor(C_ACCENT))
            gradient.setColorAt(1, QtGui.QColor("#63C7F3"))
            painter.setBrush(gradient)
            rect.setWidth(self.width() * self._fraction)
            painter.drawRoundedRect(rect, radius, radius)


class Bridge(QtCore.QObject):
    """worker 线程 → UI 线程 的信号桥 (自动队列连接, 线程安全)。"""
    log_sig = QtCore.Signal(str)
    done_sig = QtCore.Signal(object)
    env_sig = QtCore.Signal(object)
    shop_ready_sig = QtCore.Signal(object)


class ConfirmDialog(QtWidgets.QDialog):
    """消耗确认。QDialog 挂父窗口后自动居中于父窗口。
    用法: if ConfirmDialog(self, count).exec(): ...
    (确认接 accept() / 取消接 reject(), 以 exec() 返回值判断 ——
     不要再走自定义 result 属性, 那样确认会被 accept() 抢先关闭而读不到)"""

    def __init__(self, parent, count, fast_mode=True, buy_friend=False):
        super().__init__(parent)
        self.setWindowTitle("确认开始")
        self.setFixedWidth(500)
        n = count
        gold_exp = int(round(n * (EXP_BOOKMARK / 100.0 * PRICE_BOOKMARK +
                                  EXP_MEDAL / 100.0 * PRICE_MEDAL)))
        self._base_gold = gold_exp
        self._friend_gold = int(round(n * FRIEND_EXPECTED_RATE * FRIEND_PRICE))
        self._friend_points = int(round(n * FRIEND_EXPECTED_RATE * FRIEND_AMOUNT))
        bk_exp = n * EXP_BOOKMARK / 100.0
        md_exp = n * EXP_MEDAL / 100.0

        def fmt(v):
            return format(v, ",.2f").rstrip("0").rstrip(".")

        def label(text, size=13, color=C_TEXT, weight=400):
            item = QtWidgets.QLabel(text)
            item.setStyleSheet("font-size:%dpx; color:%s; font-weight:%d;" %
                              (size, color, weight))
            return item

        def divider():
            line = QtWidgets.QFrame()
            line.setFixedHeight(1)
            line.setStyleSheet("background:#EDF0F5;")
            return line

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 22)
        lay.setSpacing(0)
        lay.addWidget(label("准备开始刷取", 21, "#1A1F2B", 600))
        lay.addSpacing(20)
        summary = QtWidgets.QHBoxLayout()
        summary.setSpacing(20)
        count_col = QtWidgets.QVBoxLayout()
        count_col.setSpacing(5)
        count_col.addWidget(label("刷取次数", 12, C_DIM))
        count_col.addWidget(label('%s <span style="font-size:14px; font-weight:400;">次</span>' %
                                  format(n, ","), 32, C_TEXT, 600))
        summary.addLayout(count_col)
        summary.addStretch()
        costs = QtWidgets.QGridLayout()
        costs.setVerticalSpacing(10)
        costs.setHorizontalSpacing(18)
        for index, (title, value, icon, color, tip) in enumerate((
                ("天空石上限", format(n * 3, ","), "gem.png", C_ACCENT,
                 "每次付费刷新消耗 3 天空石，免费刷新不消耗天空石。"),
                ("金币预计", format(gold_exp, ","), "gold.png", C_TEXT,
                 "按书签和奖牌的理论出现率及购买单价估算。"))):
            key = QtWidgets.QHBoxLayout()
            key.setSpacing(6)
            image = item_icon(icon, 18, self)
            if image is not None:
                key.addWidget(image)
            key_label = label(title, 12, C_DIM)
            key_label.setToolTip(tip)
            key.addWidget(key_label)
            costs.addLayout(key, index, 0)
            amount = label(value, 17, color, 600)
            amount.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
            costs.addWidget(amount, index, 1)
            if index == 1:
                self.lbl_expected_gold = amount
                self.lbl_gold_caption = key_label
        summary.addLayout(costs)
        lay.addLayout(summary)
        lay.addSpacing(20)
        lay.addWidget(divider())
        lay.addSpacing(16)
        lay.addWidget(label("预期获取", 13, "#3A4150", 600))
        lay.addSpacing(12)
        targets = QtWidgets.QHBoxLayout()
        targets.setSpacing(28)
        for title, draws, units, icon in (("誓约书签", bk_exp, bk_exp * PER_BOOKMARK, "bookmark.png"),
                                         ("神秘奖牌", md_exp, md_exp * PER_MEDAL, "medal.png")):
            target = QtWidgets.QHBoxLayout()
            target.setSpacing(9)
            image = item_icon(icon, 26, self)
            if image is not None:
                target.addWidget(image)
            column = QtWidgets.QVBoxLayout()
            column.setSpacing(4)
            column.addWidget(label(title, 12, C_DIM))
            column.addWidget(label("%s 抽 · %s 个" % (fmt(draws), fmt(units)), 15, C_TEXT, 600))
            target.addLayout(column)
            target.addStretch()
            targets.addLayout(target, 1)
        lay.addLayout(targets)
        lay.addSpacing(12)
        self.friend_estimate = label(
            '<img src="%s" width="18" height="18"> 友情点数预计 <b>%s 点</b> · 金币 %s' %
            ((paths.resource_root() / "gui/icons/friend.png").as_posix(),
             format(self._friend_points, ","), format(self._friend_gold, ",")), 12, C_DIM)
        self.friend_estimate.setToolTip("按每页约 %g%% 出现、每份 50 点和 18,000 金币估算。" %
                                       (FRIEND_EXPECTED_RATE * 100))
        self.friend_estimate.setContentsMargins(0, 0, 0, 6)
        lay.addWidget(self.friend_estimate)
        lay.addWidget(label("金币与产出为期望值，实际随刷取结果变化。", 11, C_DIM))
        lay.addSpacing(16)
        lay.addWidget(divider())
        lay.addSpacing(16)
        self.var_fast_mode = QtWidgets.QCheckBox("快速刷取（推荐）")
        self.var_fast_mode.setChecked(bool(fast_mode))
        self.var_fast_mode.setToolTip(HOVER_HELP["快速刷取"])
        self.var_fast_mode.setStyleSheet("QCheckBox { font-size:13px; color:#3A4150; }")
        lay.addWidget(self.var_fast_mode)
        lay.addSpacing(12)
        friend_row = QtWidgets.QHBoxLayout()
        self.var_buy_friend = QtWidgets.QCheckBox("购买友情点数")
        self.var_buy_friend.setIcon(QtGui.QIcon(str(paths.resource_root() / "gui/icons/friend.png")))
        self.var_buy_friend.setIconSize(QtCore.QSize(20, 20))
        self.var_buy_friend.setChecked(bool(buy_friend))
        self.var_buy_friend.setToolTip(HOVER_HELP["购买友情点数"])
        self.var_buy_friend.setStyleSheet("QCheckBox { font-size:13px; color:#3A4150; }")
        friend_row.addWidget(self.var_buy_friend)
        friend_row.addStretch()
        price = label("%s 金币 / %d 点" % (format(FRIEND_PRICE, ","), FRIEND_AMOUNT), 12, C_DIM)
        price.setToolTip(HOVER_HELP["购买友情点数"])
        friend_row.addWidget(price)
        lay.addLayout(friend_row)
        self.var_buy_friend.toggled.connect(self._update_gold_estimate)
        self._update_gold_estimate(self.var_buy_friend.isChecked())
        lay.addSpacing(24)
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(10)
        row.addStretch(1)
        b_cancel = FeedbackButton("取消")
        b_cancel.setObjectName("flat")
        b_cancel.setFixedSize(100, 40)
        b_cancel.setAutoDefault(False)
        b_cancel.setCursor(QtCore.Qt.PointingHandCursor)
        b_cancel.clicked.connect(self.reject)
        b_ok = FeedbackButton("开始刷取")
        b_ok.setObjectName("accent")
        b_ok.setFixedSize(136, 40)
        b_ok.setDefault(True)
        b_ok.setCursor(QtCore.Qt.PointingHandCursor)
        b_ok.clicked.connect(self.accept)
        row.addWidget(b_cancel)
        row.addWidget(b_ok)
        lay.addLayout(row)

    def _update_gold_estimate(self, enabled):
        total = self._base_gold + (self._friend_gold if enabled else 0)
        self.lbl_expected_gold.setText(format(total, ","))
        tip = ("书签、奖牌预计金币 %s；友情点数预计金币 %s，按每页约 %g%% 估算。" %
               (format(self._base_gold, ","), format(self._friend_gold, ","), FRIEND_EXPECTED_RATE * 100) if enabled else
               "按书签和奖牌的参考出现率及购买单价估算。")
        self.lbl_expected_gold.setToolTip(tip)
        self.lbl_gold_caption.setToolTip(tip)
        self.friend_estimate.setVisible(bool(enabled))
        if self.isVisible():
            self.adjustSize()

    @property
    def fast_mode_result(self):
        return self.var_fast_mode.isChecked()

    @property
    def buy_friend_result(self):
        return self.var_buy_friend.isChecked()


def history_time(value):
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return "未记录"


class SettlementPanel(QtWidgets.QWidget):
    """结算与内嵌历史详情共用内容，历史使用较大的阅读字号。"""

    def __init__(self, parent, s, stopped=False, virtual=False, history=None):
        super().__init__(parent)
        simulated = virtual or bool(history and history.get("mode") == "simulation")
        n = s.get("refreshes", 0)
        fbk = s.get("found", {}).get("mul_誓约书签", 0)
        fmd = s.get("found", {}).get("mul_神秘奖牌", 0)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(20 if history else 18)
        heading = QtWidgets.QHBoxLayout()
        heading.setSpacing(16)
        head = QtWidgets.QLabel("运势模拟记录" if history and simulated else "刷取记录" if history else "测试结算（模拟）" if virtual else
                                "异常结束 — 已记录的数据" if s.get("end_status") == "failed" else
                                "已停止 — 结算" if stopped else "结算")
        head.setStyleSheet("font-size:%dpx; font-weight:600; color:%s;"
                           % (22 if history else 19, C_GOLD if stopped and not history else "#1A1F2B"))
        head.setWordWrap(True)
        heading.addWidget(head, 1)
        count = QtWidgets.QLabel('刷取 <b style="color:#3A4150;">%s</b> 次' % format(n, ','))
        count.setStyleSheet("font-size:14px; color:#697487;")
        heading.addWidget(count, 0, QtCore.Qt.AlignVCenter)
        lay.addLayout(heading)
        evaluation = None
        if history:
            evaluation, saved = record_evaluation(history)
            metadata = QtWidgets.QLabel("刷取时间：%s" % history_time(history["started_at"]) if simulated else
                                       "开始：%s · %s\n结束：%s" % (
                                           history_time(history["started_at"]), record_status(history), history_time(history["ended_at"])))
            metadata.setStyleSheet("font-size:12px; color:#8792A2;")
            metadata.setTextFormat(QtCore.Qt.PlainText)
            metadata.setWordWrap(True)
            metadata.setToolTip("来源：%s · 助手 %s · 运势算法 %s" % (
                "命令行" if history["source"] == "console" else "GUI",
                history["app_version"], history["luck_version"]))
            lay.addWidget(metadata)
            if simulated:
                head.setToolTip("模拟刷取结果，消耗与时长为估算；开启模拟显示后参与汇总。")
            if history["status"] in ("failed", "interrupted") or history.get("error"):
                warning = QtWidgets.QLabel("此记录不计入累计，仅显示最后确认的数据。" +
                                          ("\n" + history["error"] if history.get("error") else ""))
                warning.setTextFormat(QtCore.Qt.PlainText)
                warning.setWordWrap(True)
                warning.setStyleSheet("font-size:13px; color:#B7791F;")
                lay.addWidget(warning)
        elif s.get("end_reason"):
            warning = QtWidgets.QLabel("仅显示已确认的数据，本局不计入汇总。\n" + s["end_reason"])
            warning.setTextFormat(QtCore.Qt.PlainText)
            warning.setWordWrap(True)
            warning.setStyleSheet("font-size:13px; color:#B7791F;")
            lay.addWidget(warning)
        if s.get("stop_cause") == "insufficient_skystones":
            notice = QtWidgets.QLabel(SKYSTONE_SHORTAGE_MESSAGE)
            notice.setStyleSheet("font-size:13px; color:#B7791F;")
            lay.addWidget(notice)
        # 两列产出使用相同对齐，抽数优先，概率和单项运势紧随各自道具。
        outputs = QtWidgets.QHBoxLayout()
        outputs.setSpacing(24)
        for label, key, exp, per, lp in (
                ("誓约书签", "mul_誓约书签", EXP_BOOKMARK, PER_BOOKMARK, 0.04),
                ("神秘奖牌", "mul_神秘奖牌", EXP_MEDAL, PER_MEDAL, 0.01)):
            c = s.get("found", {}).get(key, 0)
            metric = ResultMetric(label, "bookmark.png" if key == "mul_誓约书签" else "medal.png",
                                  primary=True, color=C_GOLD, parent=self)
            metric.value.setText('%s <span style="font-size:16px;">抽</span> '
                                 '<span style="font-size:12px; color:#8792A2; font-weight:400;">'
                                 '（%s 个）</span>' % (format(c, ','), format(c * per, ',')))
            actual = "%.2f%%" % (c * 100.0 / n) if n else "—"
            metric.note.setText("实测 <b>%s</b> · 期望 %.0f%%" % (actual, exp))
            r = evaluation["bookmarks" if key == "mul_誓约书签" else "medals"] if evaluation else luck_single(n, c, lp)
            rating = QtWidgets.QLabel("%s  %s" % (r["tier"], fmt_pct(r["pct"])) if r["rated"] else "样本过少")
            rating.setStyleSheet("font-size:14px; font-weight:600; color:%s;" %
                                (r["color"] if r["rated"] else "#9AA0AC"))
            rating.setWordWrap(True)
            rating.setToolTip("%s的运势百分位，越高越欧；综合评价见下方总评。" % label)
            metric.column.insertWidget(metric.column.count() - 1, rating)
            outputs.addWidget(metric, 1)
        lay.addLayout(outputs)
        friendship = s.get("found", {}).get(FRIEND_TARGET, 0) * FRIEND_AMOUNT
        if s.get("buy_friend") or friendship:
            friend_row = QtWidgets.QHBoxLayout()
            friend_row.setSpacing(6)
            image = item_icon("friend.png", 20, self)
            if image is not None:
                friend_row.addWidget(image)
            caption = QtWidgets.QLabel("友情点数")
            caption.setStyleSheet("font-size:13px; color:#697487;")
            friend_row.addWidget(caption)
            value = QtWidgets.QLabel("%s 点" % format(friendship, ','))
            value.setStyleSheet("font-size:17px; font-weight:600; color:%s;" % C_OK)
            friend_row.addWidget(value)
            friend_row.addStretch(1)
            lay.addLayout(friend_row)
        line = QtWidgets.QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background:#E8EEF5; border:none;")
        lay.addWidget(line)
        # 综合运势保留原有计算、说明入口和极端称号特效。
        rt = evaluation["total"] if evaluation else luck(n, fbk, fmd)
        overall = QtWidgets.QHBoxLayout()
        overall.setSpacing(8)
        caption = QtWidgets.QLabel("运势总评")
        caption.setStyleSheet("font-size:14px; color:#697487;")
        overall.addWidget(caption)
        overall.addWidget(InfoButton("运势"))
        overall.addStretch(1)
        result = LuckLabel("%s  %s" % (rt["tier"], fmt_pct(rt["pct"])) if rt["rated"] else "样本过少")
        result.setStyleSheet("font-size:21px; font-weight:600; color:%s;" % (rt["color"] if rt["rated"] else "#9AA0AC"))
        result.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        overall.addWidget(result)
        lay.addLayout(overall)
        result.set_extreme(rt["tier"] if rt["rated"] else "")
        if history:
            result.setToolTip("当时保存的运势评价" if saved else "未保存原始评价，按当前算法计算")
        costs = QtWidgets.QHBoxLayout()
        costs.setSpacing(18)
        for label, value, icon in (
                ("模拟天空石消耗" if simulated and not history else "天空石消耗", format(s.get("spent_diamond", 0), ","), "gem.png"),
                ("模拟金币消耗" if simulated and not history else "金币消耗", format(s.get("spent_gold", 0), ","), "gold.png"),
                ("估算时长" if simulated else "运行时长", "%.1f 分钟" % s.get("minutes", 0), None)):
            metric = ResultMetric(label, icon, parent=self)
            metric.value.setText(value)
            metric.note.hide()
            costs.addWidget(metric, 1)
        lay.addLayout(costs)
        if history:
            store = getattr(parent, "_store", None)
            root = store.root if store is not None else paths.data_root()
            try:
                log_file = (root / history["log_path"]).resolve()
                log_file.relative_to(root.resolve())
            except (ValueError, OSError):
                log_file = None
            available = log_file is not None and log_file.is_file()
            self.btn_history_log = FeedbackButton("查看本局日志" if available else "日志已清理")
            self.btn_history_log.setObjectName("ghost")
            self.btn_history_log.setEnabled(available)
            self.btn_history_log.clicked.connect(
                lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(log_file))))
            lay.addWidget(self.btn_history_log, 0, QtCore.Qt.AlignLeft)
        lay.addStretch(1)


class SettlementDialog(QtWidgets.QDialog):
    def __init__(self, parent, s, stopped=False, virtual=False, history=None):
        super().__init__(parent)
        self._store = getattr(parent, "_store", None)
        self.setWindowTitle("历史详情" if history else "结算")
        self.setFixedWidth(500)
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 20)
        layout.setSpacing(18)
        panel = SettlementPanel(self, s, stopped, virtual, history)
        layout.addWidget(panel)
        if hasattr(panel, "btn_history_log"):
            self.btn_history_log = panel.btn_history_log
        close = FeedbackButton("关闭")
        close.setObjectName("accent")
        close.setFixedSize(140, 36)
        close.clicked.connect(self.accept)
        layout.addWidget(close, 0, QtCore.Qt.AlignHCenter)
        # 双列内容按实际宽度计算高度，避免换行预估留下过大的空白。
        self.ensurePolished()
        layout.activate()
        self.resize(self.width(), layout.totalHeightForWidth(self.width()))
        self.exec()


from gui.history_ui import ChoiceButton, HistoryPage as BaseHistoryPage, ResultMetric, item_icon


class HistoryPage(BaseHistoryPage):
    def __init__(self, parent, store):
        super().__init__(parent, store, FeedbackButton, LuckLabel, SettlementPanel,
                         RoundIconButton, App._tool_icon("back"))


CONFIG_FILE = paths.app_root() / "config.json"


def load_config():
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_config(cfg):
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


class MuMuDevicePicker(QtWidgets.QWidget):
    """以 MuMu 返回的编号和名称填充刷取设备下拉框。"""
    changed = QtCore.Signal()
    detected = QtCore.Signal(int, object, str)

    def __init__(self):
        super().__init__()
        self._directory = None
        self._preferred = None
        self._revision = 0
        self._needs_load = False
        self.devices = []
        self.choice = ChoiceButton()
        self.choice.setFixedWidth(214)
        self.choice.setAccessibleName("刷取设备")
        self.choice.setEnabled(False)
        self.choice.setText("请先确认路径")
        self.choice.currentIndexChanged.connect(lambda _: self.changed.emit())
        self.status = QtWidgets.QLabel()
        self.status.setWordWrap(True)
        self.status.setStyleSheet("font-size:11px; color:#697487;")
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("刷取设备"))
        row.addWidget(self.choice)
        reload_button = FeedbackButton("重新检测")
        reload_button.setObjectName("ghost")
        reload_button.clicked.connect(self._reload)
        row.addWidget(reload_button)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(self.status)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._load)
        self.detected.connect(self._apply_devices)

    @property
    def ready(self):
        return self.choice.currentData() is not None

    @property
    def saved_index(self):
        if not self.devices:
            return self._preferred
        return self.choice.currentData() if len(self.devices) > 1 else None

    def set_directory(self, directory, preferred=None):
        if directory != self._directory:
            self._directory = directory
            self._reset(preferred)

    def _reload(self):
        if self._directory is not None:
            selected = self.choice.currentData() if self.devices else self._preferred
            self._reset(selected)

    def _reset(self, preferred):
        self._revision += 1
        self._preferred = preferred
        self._needs_load = self._directory is not None
        self._timer.stop()
        self.devices = []
        self.choice.clear()
        self.choice.setEnabled(False)
        self.choice.setText("正在检测设备…" if self._needs_load else "请先确认路径")
        self.status.clear()
        self.changed.emit()
        if self._needs_load and self.isVisible():
            self._timer.start(220)

    def showEvent(self, event):
        super().showEvent(event)
        if self._needs_load:
            self._timer.start(220)

    def _load(self):
        self._needs_load = False
        revision, directory = self._revision, self._directory
        owner = weakref.ref(self)

        def read():
            try:
                devices, error = list_instances(directory or None), ""
            except MuMuError as failure:
                devices, error = [], str(failure)
            picker = owner()
            if picker is not None:
                try:
                    picker.detected.emit(revision, devices, error)
                except RuntimeError:
                    pass  # 对话框已关闭并销毁

        threading.Thread(target=read, daemon=True).start()

    def _apply_devices(self, revision, devices, error):
        if revision != self._revision:
            return
        self.devices = devices
        with QtCore.QSignalBlocker(self.choice):
            self.choice.clear()
            if len(devices) > 1:
                self.choice.addItem("选择刷取设备", None)
            for position, (index, name) in enumerate(devices):
                label = ("#%d · %s" % (index, name)) if name else "#%d" % index
                display = self.choice.fontMetrics().elidedText(label, QtCore.Qt.ElideRight, 168)
                self.choice.addItem(display, index)
                if len(devices) > 1 and index == self._preferred:
                    self.choice.setCurrentIndex(position + 1)
            if not devices:
                self.choice.setText("未检测到设备")
        self.choice.setEnabled(len(devices) > 1)
        message = error
        if len(devices) == 1:
            message = "只有一个设备，已自动选择。"
        elif len(devices) > 1:
            message = "选中第七史诗所在的设备。"
        self.status.setText(message)
        self.changed.emit()


ONBOARD_STEPS = [
    ("onboard/1_menu.png", "打开 MuMu 设备设置",
     "打开 MuMu 模拟器 → 点击右上角「≡」菜单 → 选择「设备设置」。"),
    ("onboard/2_resolution.png", "设置分辨率与 DPI",
     "「设备设置 → 显示」→ 分辨率设置为「1280 × 720, 240 DPI」。\n"
     "助手所有识别坐标都基于此分辨率, 其它分辨率无法工作。"),
    ("onboard/3_click_fx.png", "关闭画面点击效果",
     "「游戏设置 → 效果」→ 「画面点击效果」选择「关」, 减少画面识别干扰。"),
    ("onboard/4_lobby_mode.png", "关闭大厅观赏模式",
     "「游戏设置 → 游戏详细设置」→ 「大厅观赏模式」选择「关」。\n"
     "开启后大厅菜单无法被助手操作, 会导致启动失败。"),
    ("onboard/5_cafe.png", "将大厅壁纸设为咖啡馆",
     "游戏内打开「大厅设置」→ 选择「咖啡馆」→ 点「设为大厅」。\n"
     "大厅识别锚点基于咖啡馆壁纸，必须设置。"),
]


class OnboardingImage(QtWidgets.QLabel):
    """按展示区大小等比例缩放截图，保留标注和完整画面。"""

    def __init__(self, path):
        super().__init__()
        self._source = QtGui.QPixmap(str(path))
        self.setAlignment(QtCore.Qt.AlignCenter)
        self.setMargin(6)
        self.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Ignored)
        self.setStyleSheet("background:#F7F9FC; border:1px solid #E8EEF5; border-radius:8px;")
        self.setPixmap(self._source)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        available = self.contentsRect().adjusted(self.margin(), self.margin(),
                                                 -self.margin(), -self.margin()).size()
        if not available.isEmpty() and not self._source.isNull():
            self.setPixmap(self._source.scaled(available, QtCore.Qt.KeepAspectRatio,
                                               QtCore.Qt.SmoothTransformation))


class OnboardingDialog(QtWidgets.QDialog):
    """首次启动引导向导: 欢迎 → 路径配置 → 前置设置 ×5 → 结束。"""

    def __init__(self, parent, mumu_dir="", mumu_index=None):
        super().__init__(parent)
        self.setWindowTitle("首次启动引导")
        self.setFixedSize(860, 640)
        self.mumu_dir_result = mumu_dir
        self.mumu_index_result = mumu_index
        manager, adb = find_mumu(mumu_dir) if mumu_dir else (None, None)
        self._saved_mumu_dir = str(manager.parent) if adb else None
        self._saved_mumu_index = mumu_index
        self._path_skipped = False          # 路径页跳过标记 (跳过后允许下一步)
        self._path_search_failed = False
        shell = QtWidgets.QHBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)
        sidebar = QtWidgets.QFrame()
        sidebar.setFixedWidth(166)
        sidebar.setStyleSheet("QFrame { background:#F4F8FC; border:none; }")
        side = QtWidgets.QVBoxLayout(sidebar)
        side.setContentsMargins(20, 28, 18, 24)
        side.setSpacing(8)
        brand = QtWidgets.QLabel("E7")
        brand.setFixedSize(38, 38)
        brand.setAlignment(QtCore.Qt.AlignCenter)
        brand.setStyleSheet("background:#E3F2FD; color:#168BD1; border-radius:10px;"
                            "font-size:18px; font-weight:700;")
        side.addWidget(brand)
        product = QtWidgets.QLabel("刷书签助手")
        product.setStyleSheet("font-size:15px; font-weight:600; color:#232833;")
        side.addWidget(product)
        guide = QtWidgets.QLabel("首次使用指南")
        guide.setStyleSheet("font-size:11px; color:#7C8494;")
        side.addWidget(guide)
        side.addSpacing(32)
        self._phase_labels = []
        for number, text in enumerate(("欢迎", "路径配置", "前置准备", "完成"), 1):
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(10)
            marker = QtWidgets.QLabel(str(number))
            marker.setFixedSize(24, 24)
            marker.setAlignment(QtCore.Qt.AlignCenter)
            label = QtWidgets.QLabel(text)
            row.addWidget(marker)
            row.addWidget(label, 1)
            side.addLayout(row)
            side.addSpacing(14)
            self._phase_labels.append((marker, label))
        side.addStretch(1)
        hint = QtWidgets.QLabel("完成设置后，\n即可开始自动刷取。")
        hint.setStyleSheet("font-size:11px; color:#939DAC;")
        side.addWidget(hint)
        shell.addWidget(sidebar)

        content = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(content)
        lay.setContentsMargins(30, 28, 30, 22)
        lay.setSpacing(18)
        shell.addWidget(content, 1)

        self.stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.stack, 1)

        self._page_welcome()
        self._page_paths(mumu_dir)
        for step, (fname, title, text) in enumerate(ONBOARD_STEPS, 1):
            self._page_image(fname, title, text, step)
        self._page_final()
        self.total = self.stack.count()

        # 底部导航
        nav = QtWidgets.QHBoxLayout()
        self.btn_prev = FeedbackButton("上一步")
        self.btn_prev.setObjectName("ghost")
        self.btn_prev.setFixedSize(88, 40)
        self.btn_prev.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_prev.clicked.connect(self._go_prev)
        nav.addWidget(self.btn_prev)
        self.lbl_step = QtWidgets.QLabel("")
        self.lbl_step.setStyleSheet("font-size:11px; color:#9AA0AC;")
        nav.addWidget(self.lbl_step)
        nav.addStretch(1)
        self.btn_skip = FeedbackButton("跳过")
        self.btn_skip.setObjectName("ghost")
        self.btn_skip.setFixedSize(80, 40)
        self.btn_skip.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_skip.clicked.connect(self._skip_paths)
        self.btn_skip.setVisible(False)
        nav.addWidget(self.btn_skip)
        self.btn_next = FeedbackButton("下一步")
        self.btn_next.setObjectName("accent")
        self.btn_next.setFixedSize(128, 40)
        self.btn_next.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_next.clicked.connect(self._go_next)
        nav.addWidget(self.btn_next)
        lay.addLayout(nav)
        self._sync()

    def _mk_title(self, text):
        head = QtWidgets.QLabel(text)
        head.setWordWrap(True)
        head.setStyleSheet("font-size:25px; font-weight:600; color:#1A1F2B;")
        return head

    def _new_page(self, section, title):
        pg = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(pg)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(14)
        kicker = QtWidgets.QLabel(section)
        kicker.setStyleSheet("font-size:11px; font-weight:600; color:#168BD1;")
        v.addWidget(kicker)
        v.addWidget(self._mk_title(title))
        return pg, v

    def _page_welcome(self):
        pg, v = self._new_page("欢迎使用", "把重复操作，交给助手。")
        scope = QtWidgets.QLabel("适用范围  ·  Windows 10/11 64 位电脑 ＋ MuMu ＋《第七史诗》国服")
        scope.setStyleSheet("font-size:13px; font-weight:600; color:#34465A; background:#EFF7FD;"
                            "border-radius:6px; padding:10px 12px;")
        scope.setWordWrap(True)
        v.addWidget(scope)
        intro = QtWidgets.QLabel("自动刷新秘密商店，识别并购买书签和奖牌。")
        intro.setStyleSheet("font-size:13px; color:#697487;")
        intro.setWordWrap(True)
        v.addWidget(intro)
        update = QtWidgets.QLabel("如有 MuMu 或游戏更新，请先完成更新，再开始刷取。")
        update.setWordWrap(True)
        update.setStyleSheet("font-size:12px; font-weight:600; color:#34465A;")
        v.addWidget(update)
        v.addSpacing(8)
        features = QtWidgets.QGridLayout()
        features.setHorizontalSpacing(24)
        features.setVerticalSpacing(22)
        for index, (title, text) in enumerate((
                ("一键刷取", "选好次数，即可开始"),
                ("模拟器外部运行", "电脑端运行，通过截图与点击操作"),
                ("掉线自动恢复", "自动处理掉线、公告与未知弹窗"),
                ("快速刷取", "无购买时实测平均约 3 秒一刷"),
                ("自动启动游戏", "模拟器和游戏没开，也能开始"),
                ("运势评价", "欧皇还是非酋，一测便知"))):
            item = QtWidgets.QVBoxLayout()
            item.setSpacing(5)
            heading = QtWidgets.QLabel("·  " + title)
            heading.setStyleSheet("font-size:13px; font-weight:600; color:#34465A;")
            detail = QtWidgets.QLabel(text)
            detail.setWordWrap(True)
            detail.setStyleSheet("font-size:12px; color:#7C8494;")
            item.addWidget(heading)
            item.addWidget(detail)
            features.addLayout(item, index // 2, index % 2)
        v.addLayout(features)
        v.addStretch(1)
        warn = QtWidgets.QLabel("提示：自动化操作存在账号限制、封禁及误操作风险。"
                                "请先阅读随附 NOTICE.md 中的风险与免责声明，再自行决定是否使用。")
        warn.setWordWrap(True)
        warn.setStyleSheet("font-size:11px; color:#9AA0AC;")
        v.addWidget(warn)
        self.stack.addWidget(pg)

    def _page_paths(self, mumu_dir):
        pg, v = self._new_page("路径配置", "连接 MuMu 模拟器")
        desc = QtWidgets.QLabel(
            "先试试自动搜索，也可以浏览或粘贴 MuMu 的安装路径。")
        desc.setStyleSheet("font-size:13px; color:#697487;")
        desc.setWordWrap(True)
        v.addWidget(desc)
        v.addSpacing(14)
        field_title = QtWidgets.QLabel("MuMu 安装路径")
        field_title.setStyleSheet("font-size:13px; font-weight:600; color:#34465A;")
        v.addWidget(field_title)
        row = QtWidgets.QHBoxLayout()
        self.ent_mumu = QtWidgets.QLineEdit(mumu_dir)
        self.ent_mumu.setPlaceholderText(r"例如：E:\Program Files\Netease\MuMu")
        self.ent_mumu.setFixedHeight(42)
        self.ent_mumu.textChanged.connect(self._path_edited)
        self.ent_mumu.editingFinished.connect(
            lambda: self.ent_mumu.setText(normalize_mumu_path(self.ent_mumu.text())))
        row.addWidget(self.ent_mumu, 1)
        b_browse = FeedbackButton("浏览")
        b_browse.setObjectName("flat")
        b_browse.setFixedSize(76, 42)
        b_browse.setCursor(QtCore.Qt.PointingHandCursor)
        b_browse.clicked.connect(self._browse_mumu)
        row.addWidget(b_browse)
        v.addLayout(row)
        row2 = QtWidgets.QHBoxLayout()
        b_auto = FeedbackButton("自动搜索")
        b_auto.setObjectName("flat")
        b_auto.setFixedSize(104, 38)
        b_auto.setCursor(QtCore.Qt.PointingHandCursor)
        b_auto.clicked.connect(self._auto_find)
        row2.addWidget(b_auto)
        row2.addStretch(1)
        self.btn_path_help = FeedbackButton("找不到路径？")
        self.btn_path_help.setObjectName("ghost")
        self.btn_path_help.setFixedSize(112, 38)
        self.btn_path_help.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_path_help.setCheckable(True)
        row2.addWidget(self.btn_path_help)
        v.addLayout(row2)
        self.lbl_find = QtWidgets.QLabel("")
        self.lbl_find.setWordWrap(True)
        self.lbl_find.setMinimumHeight(46)
        v.addWidget(self.lbl_find)
        self.device_picker = MuMuDevicePicker()
        self.device_picker.changed.connect(self._sync)
        v.addWidget(self.device_picker)
        devices_hint = QtWidgets.QLabel(
            "MuMu 刚打开时的「设备」页就是多开管理。请对照卡片左上角的编号，选择装有《第七史诗》的设备。"
            "默认名称没有数字后缀的设备是 #0。")
        devices_hint.setWordWrap(True)
        devices_hint.setStyleSheet("font-size:12px; color:#697487;")
        v.addWidget(devices_hint)
        self.path_help = QtWidgets.QLabel(
            "如何手动找到 MuMu？\n"
            "1. 在 Windows 开始菜单搜索 MuMu，右键选择「打开文件位置」。"
            "如果打开的是快捷方式所在文件夹，再右键 MuMu 快捷方式，选择「打开文件所在的位置」。\n"
            "2. 复制资源管理器地址栏的完整路径，粘贴到上方。")
        self.path_help.setWordWrap(True)
        self.path_help.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.path_help.setStyleSheet("font-size:12px; color:#586679; background:#F4F8FC;"
                                     "border-radius:6px; padding:10px 12px;")
        self.path_help.hide()
        self.btn_path_help.toggled.connect(self.path_help.setVisible)
        v.addWidget(self.path_help)
        v.addStretch(1)
        note = QtWidgets.QLabel("也可以跳过此步，稍后在设置中填写。")
        note.setWordWrap(True)
        note.setStyleSheet("font-size:12px; color:#7C8494;")
        v.addWidget(note)
        self.stack.addWidget(pg)

    def _page_image(self, fname, title, text, step):
        pg, v = self._new_page("前置准备 · %d / %d" % (step, len(ONBOARD_STEPS)), title)
        row = QtWidgets.QHBoxLayout()
        tag = QtWidgets.QLabel("操作入口" if step == 1 else "建议关闭" if step == 3 else "必须设置")
        tag.setStyleSheet("font-size:11px; color:#168BD1; background:#EFF7FD;"
                          "border-radius:4px; padding:4px 8px;")
        row.addWidget(tag)
        row.addStretch(1)
        v.addLayout(row)
        img = OnboardingImage(paths.resource_root() / "gui" / fname)
        v.addWidget(img, 1)
        cap = QtWidgets.QLabel(text)
        cap.setStyleSheet("font-size:13px; color:#586679;")
        cap.setWordWrap(True)
        v.addWidget(cap)
        self.stack.addWidget(pg)

    def _page_final(self):
        pg, v = self._new_page("完成设置", "准备就绪，开始刷取。")
        done = QtWidgets.QLabel("✓")
        done.setFixedSize(56, 56)
        done.setAlignment(QtCore.Qt.AlignCenter)
        done.setStyleSheet("font-size:28px; color:#21A65A; background:#EFFAF4; border-radius:28px;")
        v.addWidget(done)
        v.addSpacing(8)
        for number, title, text in (
                ("01", "选择次数", "在主界面左侧选择预设，或输入自定义次数。"),
                ("02", "开始刷取", "模拟器和游戏未开启也可直接开始，助手会自行拉起。"),
                ("03", "随时切换简洁模式", "点击右上角的收起图标可切换简洁模式，运行中可随时停止。")):
            title_label = QtWidgets.QLabel(number + "  " + title)
            title_label.setStyleSheet("font-size:13px; font-weight:600; color:#34465A;")
            detail = QtWidgets.QLabel(text)
            detail.setWordWrap(True)
            detail.setStyleSheet("font-size:12px; color:#7C8494;")
            v.addWidget(title_label)
            v.addWidget(detail)
        v.addStretch(1)
        tip = QtWidgets.QLabel("开始前请确认账号已登录，推荐从大厅或商店开始。")
        tip.setWordWrap(True)
        tip.setStyleSheet("font-size:12px; color:#7C8494;")
        v.addWidget(tip)
        author = QtWidgets.QLabel("e7 刷书签助手 · 作者: mistgray")
        author.setStyleSheet("font-size:12px; color:#9AA0AC;")
        v.addWidget(author)
        self.stack.addWidget(pg)

    def _browse_mumu(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "选择 MuMu 安装目录")
        if d:
            self.ent_mumu.setText(d.replace("/", "\\"))

    def _auto_find(self):
        manager, adb = find_mumu()
        if manager and adb:
            self._path_skipped = False
            self._path_search_failed = False
            self.ent_mumu.setText(str(manager.parent))
        else:
            self._path_skipped = False
            self._path_search_failed = True
            self.btn_path_help.setChecked(True)
        self._sync()

    def _path_edited(self):
        self._path_skipped = False
        self._path_search_failed = False
        self._sync()

    def _go_prev(self):
        i = self.stack.currentIndex() - 1
        self.stack.setCurrentIndex(max(0, i))
        self._sync()

    def _selected_mumu_dir(self):
        directory = normalize_mumu_path(self.ent_mumu.text())
        manager, adb = find_mumu(directory) if directory else (None, None)
        return str(manager.parent) if adb else ""

    def _skip_paths(self):
        ret = QtWidgets.QMessageBox.question(
            self, "跳过路径配置",
            "跳过后由助手在运行时搜索 MuMu。\n"
            "也可以之后在设置中选择安装目录。\n\n确定跳过吗？")
        if ret == QtWidgets.QMessageBox.Yes:
            self._path_skipped = True
            self._sync()

    def _go_next(self):
        if self.stack.currentIndex() == 1:
            directory = "" if self._path_skipped else self._selected_mumu_dir()
            if not (self._path_skipped or directory and self.device_picker.ready):
                return
            self.mumu_dir_result = directory
            self.mumu_index_result = self.device_picker.saved_index if directory else None
        if self.stack.currentIndex() < self.total - 1:
            self.stack.setCurrentIndex(self.stack.currentIndex() + 1)
            self._sync()
        else:
            self.accept()

    def _sync(self):
        i = self.stack.currentIndex()
        self.lbl_step.setText("%d / %d" % (i + 1, self.total))
        phase = 0 if i == 0 else 1 if i == 1 else 3 if i == self.total - 1 else 2
        for index, (marker, label) in enumerate(self._phase_labels):
            color = C_ACCENT if index == phase else C_OK if index < phase else "#9AA5B5"
            background = "#E3F2FD" if index == phase else "#EAF6EF" if index < phase else "#EAF0F7"
            marker.setText("✓" if index < phase else str(index + 1))
            marker.setStyleSheet("font-size:11px; font-weight:600; color:%s;"
                                "background:%s; border-radius:12px;" % (color, background))
            label.setStyleSheet("font-size:12px; color:%s; font-weight:%s;"
                               % (color, "600" if index == phase else "400"))
        self.btn_prev.setEnabled(i > 0)
        self.btn_skip.setVisible(i == 1)     # 跳过仅在路径页出现
        if i == 1:
            directory = self._selected_mumu_dir()
            picker_directory = directory if directory and not self._path_skipped else None
            preferred = self._saved_mumu_index if picker_directory == self._saved_mumu_dir else None
            self.device_picker.set_directory(picker_directory, preferred)
            self.btn_next.setEnabled(self._path_skipped or self.device_picker.ready)
            if self._path_skipped:
                message, color, background = "已跳过，助手会在运行时自动搜索。", "#7C8494", "#F4F8FC"
            elif directory:
                message, color, background = "已找到 MuMu 安装目录。", "#21A65A", "#EFFAF4"
            elif self._path_search_failed:
                message, color, background = "自动搜索未找到 MuMu，请按下方步骤手动查找。", "#D64553", "#FFF3F4"
            elif self.ent_mumu.text().strip():
                message = "未定位到 MuMu，请选择更具体的安装目录。"
                color, background = "#D64553", "#FFF3F4"
            else:
                message, color, background = "请选择 MuMu 安装目录。", "#7C8494", "#F4F8FC"
            self.lbl_find.setText(message)
            self.lbl_find.setStyleSheet("font-size:12px; color:%s; background:%s;"
                                        "border-radius:6px; padding:10px 12px;" % (color, background))
        else:
            self.btn_next.setEnabled(True)
        self.btn_next.setText("完成" if i == self.total - 1 else "开始设置" if i == 0 else "下一步")


class SettingsDialog(QtWidgets.QDialog):
    """运行设置与项目联系信息。"""

    def __init__(self, parent, cfg):
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setFixedSize(560, 585)
        self.mumu_dir_result = cfg.get("mumu_dir", "")
        self.mumu_index_result = cfg.get("mumu_index")
        self._checking_initial_path = True
        self.auto_compact_result = bool(cfg.get("auto_compact", True))
        self.start_compact_result = bool(cfg.get("start_compact"))
        self.show_luck_pct_result = bool(cfg.get("show_luck_pct", False))
        shell = QtWidgets.QVBoxLayout(self)
        shell.setContentsMargins(28, 18, 28, 16)
        shell.setSpacing(14)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setStyleSheet("QTabWidget::pane { border:none; }"
            "QTabBar::tab { color:#7C8494; padding:9px 16px; margin-right:8px;"
            "border-bottom:2px solid transparent; }"
            "QTabBar::tab:selected { color:#168BD1; border-bottom:2px solid #1E9FE8; }")
        shell.addWidget(self.tabs, 1)
        general = QtWidgets.QWidget()
        self.tabs.addTab(general, "常规设置")
        lay = QtWidgets.QVBoxLayout(general)
        lay.setContentsMargins(0, 12, 0, 0)
        lay.setSpacing(10)

        s1 = QtWidgets.QLabel("MuMu 路径")
        s1.setStyleSheet("font-size:15px; font-weight:600; color:#1A1F2B;")
        lay.addWidget(s1)
        desc = QtWidgets.QLabel("选择或粘贴 MuMu 安装路径。")
        desc.setStyleSheet("font-size:12px; color:#7C8494;")
        lay.addWidget(desc)
        row = QtWidgets.QHBoxLayout()
        self.ent_mumu = QtWidgets.QLineEdit(cfg.get("mumu_dir", ""))
        self.ent_mumu.setFixedHeight(34)
        row.addWidget(self.ent_mumu, 1)
        b_browse = FeedbackButton("浏览")
        b_browse.setObjectName("flat")
        b_browse.setFixedSize(64, 34)
        b_browse.setCursor(QtCore.Qt.PointingHandCursor)
        b_browse.clicked.connect(self._browse)
        row.addWidget(b_browse)
        b_auto = FeedbackButton("自动搜索")
        b_auto.setObjectName("flat")
        b_auto.setFixedSize(100, 34)
        b_auto.setCursor(QtCore.Qt.PointingHandCursor)
        b_auto.clicked.connect(self._auto)
        row.addWidget(b_auto)
        lay.addLayout(row)
        self.lbl_state = QtWidgets.QLabel("")
        self.lbl_state.setStyleSheet("font-size:11px; color:#9AA0AC;")
        lay.addWidget(self.lbl_state)
        self.ent_mumu.textChanged.connect(self._check)
        self.ent_mumu.editingFinished.connect(
            lambda: self.ent_mumu.setText(normalize_mumu_path(self.ent_mumu.text())))

        self.device_picker = MuMuDevicePicker()
        self.device_picker.setToolTip("在 MuMu 的「设备」页查看第七史诗所在设备的编号。")
        lay.addWidget(self.device_picker)
        self._check()
        self._checking_initial_path = False

        lay.addSpacing(6)
        s2 = QtWidgets.QLabel("运行与显示")
        s2.setStyleSheet("font-size:15px; font-weight:600; color:#1A1F2B;")
        lay.addWidget(s2)
        self.var_auto_compact = QtWidgets.QCheckBox("开始刷取后自动切换到简洁模式")
        self.var_auto_compact.setChecked(self.auto_compact_result)
        self.var_auto_compact.setToolTip(HOVER_HELP["自动简洁"])
        lay.addWidget(self.var_auto_compact)
        self.var_start_compact = QtWidgets.QCheckBox("以简洁模式启动助手")
        self.var_start_compact.setChecked(self.start_compact_result)
        self.var_start_compact.setToolTip(HOVER_HELP["启动简洁"])
        lay.addWidget(self.var_start_compact)
        self.var_luck_pct = QtWidgets.QCheckBox("运势显示百分比")
        self.var_luck_pct.setChecked(self.show_luck_pct_result)
        self.var_luck_pct.setToolTip(HOVER_HELP["运势百分比"])
        lay.addWidget(self.var_luck_pct)

        lay.addSpacing(6)
        s3 = QtWidgets.QLabel("日志与数据")
        s3.setStyleSheet("font-size:15px; font-weight:600; color:#1A1F2B;")
        lay.addWidget(s3)
        store = getattr(parent, '_store', None)
        self.log_directory = (store.root if store is not None else paths.data_root()) / 'logs'
        self.log_path = QtWidgets.QLabel('<a href="logs" style="color:#159BDD;">%s</a>' %
                                        html.escape(str(self.log_directory)))
        self.log_path.setWordWrap(True)
        self.log_path.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse |
            QtCore.Qt.LinksAccessibleByMouse | QtCore.Qt.LinksAccessibleByKeyboard)
        self.log_path.setStyleSheet("font-size:12px; color:#159BDD;")
        self.log_path.linkActivated.connect(self._open_logs)
        lay.addWidget(self.log_path)
        cleanup_row = QtWidgets.QHBoxLayout()
        cleanup_row.addStretch(1)
        self.btn_clear_logs = FeedbackButton("清理旧日志和截图")
        self.btn_clear_logs.setObjectName("ghost")
        self.btn_clear_logs.setFixedHeight(34)
        self.btn_clear_logs.setEnabled(getattr(parent, "_store", None) is not None and
                                      not getattr(parent, "_is_running", False))
        self.btn_clear_logs.setToolTip("运行结束后可清理；保留刷取历史。")
        if parent is not None:
            self.btn_clear_logs.clicked.connect(parent._clear_logs)
        cleanup_row.addWidget(self.btn_clear_logs)
        lay.addLayout(cleanup_row)
        lay.addStretch(1)

        about = QtWidgets.QWidget()
        self.tabs.addTab(about, "关于与联系")
        self.about_layout = QtWidgets.QVBoxLayout(about)
        self.about_layout.setContentsMargins(0, 22, 0, 0)
        self.about_layout.setSpacing(14)
        product = QtWidgets.QLabel(APP_TITLE)
        product.setStyleSheet("font-size:22px; font-weight:600; color:#1A1F2B;")
        self.about_layout.addWidget(product)
        version = QtWidgets.QLabel("当前版本  %s" % VERSION)
        version.setStyleSheet("font-size:13px; color:#697487;")
        self.about_layout.addWidget(version)
        self.about_layout.addSpacing(12)
        contact = QtWidgets.QLabel("联系与反馈")
        contact.setStyleSheet("font-size:15px; font-weight:600; color:#1A1F2B;")
        self.about_layout.addWidget(contact)
        self.contact_label = QtWidgets.QLabel("项目反馈请使用 GitHub Issues")
        self.contact_label.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.contact_label.setStyleSheet("font-size:14px; color:#34465A;")
        self.about_layout.addWidget(self.contact_label)
        self.repository_link = QtWidgets.QLabel(
            '<a href="https://github.com/mistgray/e7-bookmark-bot" style="color:#159BDD;">'
            'GitHub · mistgray/e7-bookmark-bot</a>')
        self.repository_link.setOpenExternalLinks(True)
        self.repository_link.setWordWrap(True)
        self.repository_link.setStyleSheet("font-size:13px;")
        self.about_layout.addWidget(self.repository_link)
        license_url = QtCore.QUrl.fromLocalFile(str(paths.app_root() / 'third_party/README.md')).toString()
        licenses = QtWidgets.QLabel('界面使用 Qt/PySide6（LGPLv3） · '
            '<a href="%s" style="color:#159BDD;">第三方许可与源码说明</a>' % html.escape(license_url))
        licenses.setOpenExternalLinks(True)
        licenses.setWordWrap(True)
        licenses.setStyleSheet("font-size:12px; color:#7C8494;")
        self.about_layout.addWidget(licenses)
        self.about_layout.addStretch(1)

        btns = QtWidgets.QHBoxLayout()
        b_cancel = FeedbackButton("取消")
        b_cancel.setObjectName("ghost")
        b_cancel.setFixedSize(96, 34)
        b_cancel.setCursor(QtCore.Qt.PointingHandCursor)
        b_cancel.clicked.connect(self.reject)
        btns.addWidget(b_cancel)
        btns.addStretch(1)
        b_save = FeedbackButton("保存")
        b_save.setObjectName("accent")
        b_save.setFixedSize(96, 34)
        b_save.setCursor(QtCore.Qt.PointingHandCursor)
        b_save.clicked.connect(self._save)
        btns.addWidget(b_save)
        shell.addLayout(btns)

    def _check(self):
        directory = normalize_mumu_path(self.ent_mumu.text())
        manager, adb = find_mumu(directory) if directory else (None, None)
        selected = str(manager.parent) if adb else None if directory else ""
        preferred = self.mumu_index_result if self._checking_initial_path else None
        self.device_picker.set_directory(selected, preferred)
        if not directory:
            self.lbl_state.setText("留空时自动搜索")
            self.lbl_state.setStyleSheet("font-size:11px; color:#9AA0AC;")
        elif adb:
            self.lbl_state.setText("已找到 MuMu 安装目录。")
            self.lbl_state.setStyleSheet("font-size:11px; color:#21A65A;")
        else:
            self.lbl_state.setText("未定位到 MuMu，请选择更具体的安装目录。")
            self.lbl_state.setStyleSheet("font-size:11px; color:#D64553;")

    def _browse(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "选择 MuMu 安装目录")
        if d:
            self.ent_mumu.setText(d.replace("/", "\\"))

    def _auto(self):
        manager, adb = find_mumu()
        if manager and adb:
            current = self.ent_mumu.text().strip()
            if not current or find_mumu(current)[0] != manager:
                self.ent_mumu.setText(str(manager.parent))
            self._check()
        else:
            self.lbl_state.setText("未找到可用的 MuMu 安装，请手动浏览选择。")

    def _open_logs(self):
        try:
            self.log_directory.mkdir(parents=True, exist_ok=True)
            opened = QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(self.log_directory)))
        except OSError:
            opened = False
        if not opened:
            QtWidgets.QMessageBox.warning(self, "打开日志文件夹", "无法打开日志文件夹，请手动访问上方路径。")

    def _save(self):
        directory = normalize_mumu_path(self.ent_mumu.text())
        index = self.device_picker.saved_index
        manager, adb = find_mumu(directory or None) if directory or index is not None else (None, None)
        if adb:
            directory = str(manager.parent)
        self.mumu_dir_result = directory
        self.mumu_index_result = index
        self.auto_compact_result = self.var_auto_compact.isChecked()
        self.start_compact_result = self.var_start_compact.isChecked()
        self.show_luck_pct_result = self.var_luck_pct.isChecked()
        self.accept()


class App(QtWidgets.QMainWindow):
    def __init__(self, selftest=False):
        super().__init__()
        self.setWindowTitle("%s  %s" % (APP_TITLE, VERSION))
        self.resize(1020, 660)
        self.setMinimumSize(880, 560)
        try:
            ico = paths.resource_root() / "gui" / "icon.ico"
            if not ico.exists():
                ico = paths.resource_root() / "icon.ico"
            if ico.exists():
                self.setWindowIcon(QtGui.QIcon(str(ico)))
        except Exception:
            pass

        self._cfg = {"onboarded": True} if selftest else load_config()
        self._store = None
        self._active_session = None
        self._closing = False
        self._record_error_notified = False
        self._record_init_error = ""
        if not selftest:
            try:
                self._store = open_store()
            except Exception as error:
                self._record_init_error = str(error)
        self.q = queue.Queue()
        self.bridge = Bridge()
        self.bridge.log_sig.connect(self._receive_log)
        self.bridge.done_sig.connect(self._on_done)
        self.bridge.env_sig.connect(self._apply_env)
        self.bridge.shop_ready_sig.connect(self._on_shop_ready)
        self.bot = None
        self.worker = None
        self._stop_event = None
        self._stopped_by_user = False
        self._env_ok = False
        self._last_env = None
        self._compact = False
        self._is_running = False
        self._running_real = False
        self._compact_pin = False         # 简洁模式钉住状态
        self._geom_normal = None           # 完整模式的窗口位置 (简洁模式互不影响)
        self._progress_target = 0
        self._last_found = (0, 0)

        self._build_ui()
        # 日志回调不能将绑定自身的方法保存在自身：这会使窗口延迟到解释器
        # 销毁 Qt 后才回收，PySide6 在该退出顺序下会触发原生访问异常。
        def write_log(line, owner=weakref.ref(self)):
            window = owner()
            if window is not None:
                window._record_log(line)
        self._log = write_log
        if not selftest:
            QtCore.QTimer.singleShot(200, self._check_env_bg)
        self._env_timer = QtCore.QTimer(self)    # 环境状态周期刷新 (后台线程, 开销小)
        self._env_timer.timeout.connect(self._check_env_bg)
        if not selftest:
            self._env_timer.start(10000)
        self._stat_timer = QtCore.QTimer(self)   # 实时统计刷新
        self._stat_timer.timeout.connect(self._update_stats)
        self._stat_timer.start(120)
        # 启动横幅: 无论环境如何都显示 (要求语气, 防止未开游戏直接开刷的玩家错过)
        self._append_log("─" * 48)
        if self._record_init_error:
            self._append_log("[!] 日志初始化失败，本次无法保存历史: " + self._record_init_error)
        self._append_log("%s 就绪。开始前请确认: 分辨率 1280×720 (DPI 240) · "
                         "关闭「大厅观赏模式」 · 大厅壁纸保持咖啡馆主题" % APP_TITLE)
        # 首次启动: 欢迎语 + 操作提示 (config.json 的 onboarded 标记)
        if not self._cfg.get("onboarded"):
            self._append_log("═" * 46)
            self._append_log("★  欢迎使用 %s!" % APP_TITLE)
            self._append_log("★  首次启动将弹出引导页面, 跟随步骤约一分钟完成配置。")
            self._append_log("★  模拟器 / 游戏没开启也没关系 —— 直接开始, 助手会自动拉起它们。")
            self._append_log("★  小贴士: 左侧面板选次数开刷 · 右上角可切简洁模式 · 推荐在大厅/商店页面启动。")
            self._append_log("═" * 46)
            QtCore.QTimer.singleShot(500, self._show_onboarding)
        self._hint_timer = QtCore.QTimer(self)   # 刷新反馈灰字 (显示数秒后隐藏)
        self._hint_timer.setSingleShot(True)
        self._hint_timer.timeout.connect(lambda: self.lbl_refresh_hint.hide())
        if not selftest:
            self._apply_startup_mode()

    # ------------------------------------------------------------ UI 构建

    def _chip_label(self, text, compact=False):
        return StatusChip(text, compact=compact)

    def _icon(self, fname, size=20):
        pm = QtGui.QPixmap(str(paths.resource_root() / "gui" / "icons" / fname))
        if pm.isNull():
            return None
        lbl = QtWidgets.QLabel()
        lbl.setPixmap(pm.scaled(size, size, QtCore.Qt.KeepAspectRatio,
                                QtCore.Qt.SmoothTransformation))
        return lbl

    @staticmethod
    def _tool_icon(name, color=C_DIM):
        """工具按钮用统一线条图标, 避免系统 emoji 字体的大小/颜色差异。"""
        pm = QtGui.QPixmap(20, 20)
        pm.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(pm)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor(color), 1.5))
        if name == "settings":
            painter.drawEllipse(QtCore.QRectF(4, 4, 12, 12))
            painter.drawEllipse(QtCore.QRectF(7, 7, 6, 6))
            for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1),
                           (0.707, 0.707), (-0.707, 0.707), (0.707, -0.707), (-0.707, -0.707)):
                painter.drawLine(QtCore.QPointF(10 + dx * 6, 10 + dy * 6),
                                 QtCore.QPointF(10 + dx * 9, 10 + dy * 9))
        elif name == "refresh":
            painter.drawArc(QtCore.QRectF(3, 3, 14, 14), 35 * 16, 290 * 16)
            painter.drawLine(16, 2, 16, 6)
            painter.drawLine(16, 6, 12, 5)
        elif name == "expand":
            for x, y, dx, dy in ((3, 3, 1, 1), (17, 3, -1, 1),
                                  (3, 17, 1, -1), (17, 17, -1, -1)):
                painter.drawLine(x, y, x + dx * 5, y)
                painter.drawLine(x, y, x, y + dy * 5)
        elif name == "compact":
            for start, end in ((3, 8), (17, 12)):
                painter.drawLine(start, start, end, end)
                painter.drawLine(end, end, end, start)
                painter.drawLine(end, end, start, end)
        elif name == "history":
            painter.drawArc(QtCore.QRectF(3, 3, 14, 14), 145 * 16, -320 * 16)
            painter.drawLine(2, 3, 2, 7)
            painter.drawLine(2, 7, 6, 7)
            painter.drawLine(10, 6, 10, 10)
            painter.drawLine(10, 10, 13, 12)
        elif name == "back":
            painter.drawLine(4, 10, 16, 10)
            painter.drawLine(4, 10, 9, 5)
            painter.drawLine(4, 10, 9, 15)
        elif name == "pin":
            painter.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in
                                                 ((7, 3), (13, 3), (12, 9), (15, 12), (5, 12), (8, 9))]))
            painter.drawLine(10, 12, 10, 18)
        elif name in ("chevron_right", "chevron_down"):
            points = ((7, 5), (12, 10), (7, 15)) if name == "chevron_right" else ((5, 7), (10, 12), (15, 7))
            painter.drawPolyline(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in points]))
        painter.end()
        return QtGui.QIcon(pm)

    def _vline(self):
        ln = QtWidgets.QFrame()
        ln.setFrameShape(QtWidgets.QFrame.VLine)
        ln.setStyleSheet("background:#E4E8EF; border:none; max-width:1px;")
        ln.setFixedWidth(1)
        return ln

    def _build_ui(self):
        self.stack = QtWidgets.QStackedWidget()
        central = QtWidgets.QWidget()
        central.setObjectName("root")
        self.stack.addWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(16)

        # ---- 头部: 标题 + 状态 ----
        header = QtWidgets.QHBoxLayout()
        heading = QtWidgets.QVBoxLayout()
        heading.setSpacing(3)
        title = QtWidgets.QLabel(APP_TITLE)
        title.setObjectName("title")
        heading.addWidget(title)
        subtitle = QtWidgets.QLabel("秘密商店 · 自动刷取")
        subtitle.setObjectName("dim")
        heading.addWidget(subtitle)
        header.addLayout(heading)
        ver = QtWidgets.QLabel(VERSION)
        ver.setObjectName("version")
        header.addWidget(ver, 0, QtCore.Qt.AlignVCenter)
        header.addSpacing(8)
        header.addStretch(1)
        self.lbl_refresh_hint = QtWidgets.QLabel("")
        self.lbl_refresh_hint.setStyleSheet("font-size:12px; color:#9AA0AC;")
        self.lbl_refresh_hint.hide()
        header.addWidget(self.lbl_refresh_hint)
        header.addSpacing(6)
        self.lbl_env_emu = self._chip_label("模拟器")
        self.lbl_env_game = self._chip_label("游戏")
        self.lbl_run = self._chip_label("助手待机中")
        for w in (self.lbl_env_emu, self.lbl_env_game, self.lbl_run):
            header.addWidget(w)
            header.addSpacing(6)
        self.btn_refresh = RoundIconButton(self._tool_icon("refresh"), "重新检测环境")
        self.btn_refresh.setToolTip("重新检测模拟器/游戏状态 (每 10 秒也会自动刷新)")
        self.btn_refresh.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(lambda: self._check_env_bg(feedback=True))
        header.addWidget(self.btn_refresh)
        self.btn_settings = RoundIconButton(self._tool_icon("settings"), "设置")
        self.btn_settings.clicked.connect(self._open_settings)
        header.addWidget(self.btn_settings)
        self.btn_mode = RoundIconButton(self._tool_icon("compact"), "切换到简洁模式")
        self.btn_mode.clicked.connect(self._toggle_compact)
        header.addWidget(self.btn_mode)
        root.addLayout(header)

        # ---- 统计条 (整宽一行: 产出重点 → 消耗 → 进度 → 欧非) ----
        stats_surface = QtWidgets.QFrame()
        stats_surface.setObjectName("statsSurface")
        stats_layout = QtWidgets.QVBoxLayout(stats_surface)
        stats_layout.setContentsMargins(0, 10, 0, 8)
        stats_layout.setSpacing(12)
        strip = QtWidgets.QHBoxLayout()
        strip.setSpacing(14)
        stats_layout.addLayout(strip)
        root.addWidget(stats_surface)

        def cell(key, unit, style, icon=None, stretch=1):
            """统计条单元: 小标题 + 数值 + 子行, 按 stretch 分配宽度"""
            box = QtWidgets.QVBoxLayout()
            box.setSpacing(4)
            head = QtWidgets.QHBoxLayout()
            head.setSpacing(4)
            if icon:
                ic = self._icon(icon)
                if ic:
                    head.addWidget(ic)
            k = QtWidgets.QLabel(key)
            k.setObjectName("statKey")
            head.addWidget(k)
            head.addStretch(1)
            box.addLayout(head)
            v = StatValueLabel(unit) if key in ("誓约书签", "神秘奖牌") else QtWidgets.QLabel(unit)
            v.setStyleSheet(style)
            box.addWidget(v)
            sub = QtWidgets.QLabel("")
            sub.setStyleSheet("font-size:11px; color:#9AA0AC;")
            if key in ("誓约书签", "神秘奖牌"):
                sub.setToolTip(HOVER_HELP["产出率"])
            elif key == "进度":
                v.setToolTip(HOVER_HELP["进度"])
            box.addWidget(sub)
            strip.addLayout(box, stretch)
            return v, sub

        self.lbl_bk, self.lbl_bk_sub = cell(
            "誓约书签", "0 抽", "font-size:23px; font-weight:600; color:#D98E04;",
            icon="bookmark.png", stretch=3)
        self.lbl_md, self.lbl_md_sub = cell(
            "神秘奖牌", "0 抽", "font-size:23px; font-weight:600; color:#D98E04;",
            icon="medal.png", stretch=2)

        # 欧非 (加权总评; 位于两产出与消耗之间。档位文本为主体, 百分位小字括号在右)
        luckbox = QtWidgets.QVBoxLayout()
        luckbox.setSpacing(4)
        lhead = QtWidgets.QHBoxLayout()
        lhead.setSpacing(4)
        lk = QtWidgets.QLabel("运势")
        lk.setObjectName("statKey")
        lhead.addWidget(lk)
        lhead.addWidget(InfoButton("运势"))
        self.lbl_luck_gate = QtWidgets.QLabel("")
        self.lbl_luck_gate.setStyleSheet("font-size:10px; color:#B9BFCB;")
        lhead.addWidget(self.lbl_luck_gate)
        lhead.addStretch(1)
        luckbox.addLayout(lhead)
        self.lbl_luck = LuckLabel("——")
        self.lbl_luck.setTextFormat(QtCore.Qt.RichText)
        self.lbl_luck.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.lbl_luck.setStyleSheet("font-size:16px; font-weight:600; color:#9AA0AC;")
        luckbox.addWidget(self.lbl_luck)
        self.lbl_luck_sub = QtWidgets.QLabel("")
        self.lbl_luck_sub.setStyleSheet("font-size:11px; color:#9AA0AC;")
        self.lbl_luck_sub.setAlignment(QtCore.Qt.AlignLeft)
        luckbox.addWidget(self.lbl_luck_sub)
        strip.addLayout(luckbox, 2)

        strip.addSpacing(4)
        strip.addWidget(self._vline())
        strip.addSpacing(4)
        self.lbl_cost, self.lbl_cost_sub = cell(
            "消耗", "天空石 0", "font-size:13px; font-weight:600; color:#3A4150;",
            stretch=3)
        self.lbl_prog, self.lbl_prog_sub = cell(
            "进度", "等待开始", "font-size:14px; font-weight:600; color:#3A4150;", stretch=2)
        self.lbl_bk_sub.setText("0 个 · 期望 4%")
        self.lbl_md_sub.setText("0 个 · 期望 1%")
        self.lbl_cost_sub.setText("金币 0")
        self.lbl_prog_sub.setText("0.0 分钟")
        self.lbl_friend = QtWidgets.QLabel()
        self.lbl_friend.setStyleSheet("font-size:13px; color:#39865A;")
        self.lbl_friend.hide()
        stats_layout.addWidget(self.lbl_friend)

        # ---- 主体: 左控制 / 右日志 (日志填满剩余宽度, 不留空) ----
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(16)
        root.addLayout(body, 1)

        left_col = QtWidgets.QWidget()
        left_col.setObjectName("controlPanel")
        # QWidget 背景由 QSS 绘制, 不依赖平台默认背景。
        left_col.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        left_col.setFixedWidth(310)
        left = QtWidgets.QVBoxLayout(left_col)
        left.setContentsMargins(0, 8, 12, 8)
        left.setSpacing(10)
        body.addWidget(left_col)

        sec1 = QtWidgets.QLabel("刷取次数")
        sec1.setObjectName("sec")
        left.addWidget(sec1)

        row1 = QtWidgets.QHBoxLayout()
        row1.setSpacing(8)
        self.btn_presets = []
        for n in PRESETS:
            b = FeedbackButton(str(n))
            b.setObjectName("flat")
            b.setFixedHeight(40)
            b.setCursor(QtCore.Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, n=n: self._start_run(n))
            row1.addWidget(b, 1)
            self.btn_presets.append(b)
        left.addLayout(row1)
        hint = QtWidgets.QLabel("选择预设，或输入自定义次数")
        hint.setObjectName("dim")
        left.addWidget(hint)

        row2 = QtWidgets.QHBoxLayout()
        row2.setSpacing(8)
        self.ent_count = QtWidgets.QLineEdit()
        self.ent_count.setPlaceholderText("自定义")
        self.ent_count.setFixedHeight(42)
        self.ent_count.setFixedWidth(82)
        row2.addWidget(self.ent_count)
        self.btn_start = FeedbackButton("开始刷取")
        self.btn_start.setObjectName("accent")
        self.btn_start.setFixedHeight(42)
        self.btn_start.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_start.clicked.connect(self._start_custom)
        row2.addWidget(self.btn_start, 1)
        left.addLayout(row2)

        self.btn_stop = FeedbackButton("停止刷取")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setFixedHeight(38)
        self.btn_stop.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._stop)
        left.addWidget(self.btn_stop)

        # 调试区 (默认折叠)
        self.btn_debug = FeedbackButton("调试选项")
        self.btn_debug.setIcon(self._tool_icon("chevron_right"))
        self.btn_debug.setIconSize(QtCore.QSize(12, 12))
        self.btn_debug.setObjectName("ghost")
        self.btn_debug.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_debug.clicked.connect(self._toggle_debug)
        left.addWidget(self.btn_debug)

        self.debug_box = QtWidgets.QWidget()
        dbg = QtWidgets.QVBoxLayout(self.debug_box)
        dbg.setContentsMargins(0, 0, 0, 0)
        dbg.setSpacing(8)
        self.btn_dry = FeedbackButton("识别自检 (dry-run)")
        self.btn_dry.setToolTip(HOVER_HELP["识别自检"])
        self.btn_dry.setObjectName("flat")
        self.btn_dry.setFixedHeight(38)
        self.btn_dry.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_dry.clicked.connect(self._start_dry)   # 不受环境检测限制, 随时可用
        dbg.addWidget(self.btn_dry)
        self.var_ref = QtWidgets.QCheckBox("计数友情点数 (购买→取消)")
        self.var_ref.setToolTip(HOVER_HELP["友情点数"])
        dbg.addWidget(self.var_ref)
        row_test = QtWidgets.QHBoxLayout()
        row_test.setSpacing(8)
        self.btn_test_luck = FeedbackButton("测试运势")
        self.btn_test_luck.setObjectName("flat")
        self.btn_test_luck.setFixedSize(100, 32)
        self.btn_test_luck.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_test_luck.clicked.connect(self._test_luck)
        row_test.addWidget(self.btn_test_luck)
        self.ent_test_luck = QtWidgets.QLineEdit()
        self.ent_test_luck.setPlaceholderText("模拟刷取次数")
        self.ent_test_luck.setFixedHeight(32)
        row_test.addWidget(self.ent_test_luck, 1)
        dbg.addLayout(row_test)
        self.btn_re_onboard = FeedbackButton("重新阅读引导页面")
        self.btn_re_onboard.setObjectName("ghost")
        self.btn_re_onboard.setFixedHeight(32)
        self.btn_re_onboard.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_re_onboard.clicked.connect(self._replay_onboarding)
        dbg.addWidget(self.btn_re_onboard)
        self.debug_box.setVisible(False)                 # 默认折叠
        left.addWidget(self.debug_box)

        left.addStretch(1)
        navigation = QtWidgets.QHBoxLayout()
        navigation.setSpacing(12)
        self.btn_history = FeedbackButton()
        self.btn_history.setObjectName("historyNav")
        self.btn_history.setProperty("circular", True)
        self.btn_history.setFixedHeight(48)
        self.btn_history.setAccessibleName("刷取历史")
        self.btn_history.setToolTip("刷取历史")
        self.btn_history.setCursor(QtCore.Qt.PointingHandCursor)
        entry = QtWidgets.QHBoxLayout(self.btn_history)
        entry.setContentsMargins(2, 2, 14, 2)
        entry.setSpacing(10)
        circle = QtWidgets.QLabel()
        circle.setFixedSize(44, 44)
        circle.setAlignment(QtCore.Qt.AlignCenter)
        circle.setPixmap(self._tool_icon("history", C_ACCENT).pixmap(22, 22))
        circle.setStyleSheet("background:#EAF5FC; border:1px solid #CBE6F6; border-radius:22px;")
        caption = QtWidgets.QLabel("刷取历史")
        caption.setStyleSheet("font-size:15px; font-weight:600; color:#36506A; background:transparent;")
        for child in (circle, caption):
            child.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents)
            entry.addWidget(child)
        self.btn_history.setMinimumWidth(entry.sizeHint().width())
        self.btn_history.clicked.connect(self._open_history)
        navigation.addWidget(self.btn_history)
        navigation.addStretch(1)
        left.addLayout(navigation)
        body.addWidget(self._vline())

        # 日志区 (占据右侧全部可用宽度)
        log_panel = QtWidgets.QFrame()
        log_panel.setObjectName("logPanel")
        logcol = QtWidgets.QVBoxLayout(log_panel)
        logcol.setContentsMargins(0, 6, 0, 0)
        logcol.setSpacing(10)
        body.addWidget(log_panel, 1)
        log_head = QtWidgets.QHBoxLayout()
        lh = QtWidgets.QLabel("运行日志")
        lh.setObjectName("sec")
        log_head.addWidget(lh)
        log_head.addStretch(1)
        self.btn_logs = FeedbackButton("打开文件夹")
        self.btn_logs.setObjectName("ghost")
        self.btn_logs.setAccessibleName("打开日志文件夹")
        self.btn_logs.setToolTip("打开日志文件夹")
        self.btn_logs.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_logs.clicked.connect(self._open_logs)
        log_head.addWidget(self.btn_logs)
        b_clear = FeedbackButton("清空")
        b_clear.setObjectName("ghost")
        b_clear.setCursor(QtCore.Qt.PointingHandCursor)
        b_clear.clicked.connect(lambda: (self.txt_log.clear(), self.txt_log_c.clear()))
        log_head.addWidget(b_clear)
        logcol.addLayout(log_head)

        self.txt_log = QtWidgets.QPlainTextEdit()
        self.txt_log.setMaximumBlockCount(10000)
        self.txt_log.setObjectName("log")
        self.txt_log.setReadOnly(True)
        self.txt_log.setFrameShape(QtWidgets.QFrame.NoFrame)
        logcol.addWidget(self.txt_log, 1)

        # ---- 简洁模式页 (大幅缩小: 未运行=输入+大刷钮; 运行=停止+精简状态+3行日志) ----
        compact = QtWidgets.QWidget()
        compact.setObjectName("compactRoot")
        self.stack.addWidget(compact)
        cl = QtWidgets.QVBoxLayout(compact)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(8)

        ctop = QtWidgets.QHBoxLayout()
        ctop.setSpacing(6)
        self.lbl_c_env = self._chip_label("游戏", compact=True)
        ctop.addWidget(self.lbl_c_env)
        self.lbl_c_run = self._chip_label("待机", compact=True)
        ctop.addWidget(self.lbl_c_run)
        ctop.addStretch(1)
        self.btn_pin = FeedbackButton()
        self.btn_pin.setIcon(self._tool_icon("pin"))
        self.btn_pin.setAccessibleName("窗口置顶")
        self.btn_pin.setObjectName("flat")
        self.btn_pin.setFixedSize(24, 24)
        self.btn_pin.setCheckable(True)
        self.btn_pin.setToolTip("钉在桌面最上层 (仅简洁模式生效)")
        self.btn_pin.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_pin.toggled.connect(self._toggle_pin)
        ctop.addWidget(self.btn_pin)
        b_expand = FeedbackButton()
        b_expand.setIcon(self._tool_icon("expand"))
        b_expand.setAccessibleName("返回完整界面")
        b_expand.setObjectName("flat")
        b_expand.setFixedSize(24, 24)
        b_expand.setToolTip("返回完整界面")
        b_expand.setCursor(QtCore.Qt.PointingHandCursor)
        b_expand.clicked.connect(self._toggle_compact)
        ctop.addWidget(b_expand)
        cl.addLayout(ctop)

        # 未运行面板: 输入+刷 (同行) + 三个预设
        self.c_idle = QtWidgets.QWidget()
        cv = QtWidgets.QVBoxLayout(self.c_idle)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(12)
        row_in = QtWidgets.QHBoxLayout()
        row_in.setSpacing(6)
        self.ent_count_c = QtWidgets.QLineEdit()
        self.ent_count_c.setPlaceholderText("刷取次数")
        self.ent_count_c.setFixedHeight(40)
        row_in.addWidget(self.ent_count_c, 1)
        self.btn_c_run = FeedbackButton("刷")
        self.btn_c_run.setObjectName("accent")
        self.btn_c_run.setFixedSize(64, 40)
        self.btn_c_run.setStyleSheet("font-size:18px; font-weight:600;")
        self.btn_c_run.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_c_run.clicked.connect(self._start_custom_compact)
        row_in.addWidget(self.btn_c_run)
        cv.addLayout(row_in)

        row_p = QtWidgets.QHBoxLayout()
        row_p.setSpacing(6)
        self.btn_c_presets = []
        for n in PRESETS:
            b = FeedbackButton(str(n))
            b.setObjectName("flat")
            b.setFixedHeight(34)
            b.setCursor(QtCore.Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, n=n: self._start_run(n))
            row_p.addWidget(b, 1)
            self.btn_c_presets.append(b)
        cv.addLayout(row_p)
        cv.addStretch(1)                     # 行靠上排列, 消除中间大空隙
        cl.addWidget(self.c_idle)

        # 运行面板: 图标化纵向状态行 (刷取/天空石/金币/神秘/誓约) + 停止 + 迷你日志
        self.c_run = QtWidgets.QWidget()
        rv = QtWidgets.QVBoxLayout(self.c_run)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(7)
        self.progress_c = SmoothProgress(height=4)
        rv.addWidget(self.progress_c)

        def _c_row(icon, key):
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(5)
            ic = self._icon(icon, 16) if icon else None
            if ic:
                row.addWidget(ic)
            k = QtWidgets.QLabel(key)
            k.setStyleSheet("font-size:12px; color:#7C8494;")
            row.addWidget(k)
            row.addStretch(1)
            v = QtWidgets.QLabel("0")
            v.setStyleSheet("font-size:13px; font-weight:600; color:#232833;")
            row.addWidget(v)
            rv.addLayout(row)
            return v

        self.lbl_c_prog = _c_row(None, "刷取次数")
        self.lbl_c_gem = _c_row("gem.png", "天空石")
        self.lbl_c_gold = _c_row("gold.png", "金币")
        self.lbl_c_md = _c_row("medal.png", "奖牌")
        self.lbl_c_bk = _c_row("bookmark.png", "书签")
        self.lbl_c_friend = QtWidgets.QLabel()
        self.lbl_c_friend.setStyleSheet("font-size:12px; color:#39865A;")
        self.lbl_c_friend.hide()
        rv.addWidget(self.lbl_c_friend)
        row_luck = QtWidgets.QHBoxLayout()
        row_luck.setSpacing(5)
        kl_luck = QtWidgets.QLabel("运势")
        kl_luck.setStyleSheet("font-size:12px; color:#7C8494;")
        row_luck.addWidget(kl_luck)
        row_luck.addWidget(InfoButton("运势"))
        row_luck.addStretch(1)
        self.lbl_c_luck = LuckLabel("——", compact=True)
        self.lbl_c_luck.setTextFormat(QtCore.Qt.RichText)
        self.lbl_c_luck.setStyleSheet("font-size:13px; font-weight:600; color:#232833;")
        row_luck.addWidget(self.lbl_c_luck)
        rv.addLayout(row_luck)
        self.btn_c_stop = FeedbackButton("停止刷取")
        self.btn_c_stop.setObjectName("danger")
        self.btn_c_stop.setFixedHeight(34)
        self.btn_c_stop.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_c_stop.clicked.connect(self._stop)
        rv.addWidget(self.btn_c_stop)
        self.txt_log_c = QtWidgets.QPlainTextEdit()
        self.txt_log_c.setMaximumBlockCount(10000)
        self.txt_log_c.setObjectName("compactLog")
        self.txt_log_c.setReadOnly(True)
        self.txt_log_c.setMaximumHeight(80)     # 4 行
        rv.addWidget(self.txt_log_c)
        cl.addWidget(self.c_run)
        self.c_run.setVisible(False)        # 修复: 首次进入简洁模式时运行面板不可见

        self.setCentralWidget(self.stack)

    # ------------------------------------------------------------ 简洁模式

    def _scroll_bottom(self, tb):
        sb = tb.verticalScrollBar()
        sb.setValue(sb.maximum())
        # 模式切换/宽度变化后文档会重新换行, 等布局完成再同步一次。
        QtCore.QTimer.singleShot(0, tb, lambda: tb.verticalScrollBar().setValue(tb.verticalScrollBar().maximum()))

    def _open_settings(self):
        dlg = SettingsDialog(self, self._cfg)
        if dlg.exec():
            self._cfg.update(mumu_dir=dlg.mumu_dir_result, mumu_index=dlg.mumu_index_result)
            self._last_env = None
            self._cfg["auto_compact"] = dlg.auto_compact_result
            self._cfg["start_compact"] = dlg.start_compact_result
            self._cfg["show_luck_pct"] = dlg.show_luck_pct_result
            save_config(self._cfg)
            if getattr(self, "_last_luck", None) is not None:
                self._display_luck(self._last_luck)
            self._append_log("[ok] 设置已保存")
            if self._env_timer.isActive():
                self._check_env_bg()

    def _apply_startup_mode(self):
        if self._cfg.get("onboarded") and self._cfg.get("start_compact") and not self._compact:
            self._toggle_compact()

    def _show_onboarding(self):
        dlg = OnboardingDialog(self, self._cfg.get("mumu_dir", ""), self._cfg.get("mumu_index"))
        dlg.exec()
        if dlg.result():
            self._cfg.update(onboarded=True, mumu_dir=dlg.mumu_dir_result,
                             mumu_index=dlg.mumu_index_result)
            save_config(self._cfg)
            self._append_log("[ok] 引导完成, 配置已保存。可随时展开「调试选项」重新阅读。")
            self._apply_startup_mode()

    def _replay_onboarding(self):
        ret = QtWidgets.QMessageBox.question(
            self, "重新阅读引导",
            "将清除首次启动标记并重启程序, 重启后会弹出引导页面。\n确定重启吗?")
        if ret != QtWidgets.QMessageBox.Yes:
            return
        cfg = load_config()
        cfg["onboarded"] = False
        save_config(cfg)
        QtCore.QProcess.startDetached(sys.executable, sys.argv)
        QtWidgets.QApplication.quit()

    def _test_luck(self):
        """按书签 4%/奖牌 1% 抽样，保存独立模拟记录并显示结算。"""
        import random
        try:
            n = int(self.ent_test_luck.text().strip())
            assert 1 <= n <= 500000
        except Exception:
            self._append_log("[!] 测试运势: 请输入 1~500000 的次数")
            return
        bk_hits = [i for i in range(n) if random.random() < 0.04]
        md_hits = [i for i in range(n) if random.random() < 0.01]
        bk, md = len(bk_hits), len(md_hits)
        fake = {"refreshes": n, "spent_diamond": n * 3,
                "spent_gold": bk * PRICE_BOOKMARK + md * PRICE_MEDAL,
                "minutes": round(n * 0.1, 1),
                "found": {"mul_誓约书签": bk, "mul_神秘奖牌": md},
                "ref_count": 0, "ref_rows": [],
                "simulation_hits": {"bookmarks": bk_hits, "medals": md_hits}}
        self._append_log("─" * 48, persist=False)
        self._append_log("运势模拟：模拟刷取 %d 次 → 书签 %d 抽 · 奖牌 %d 抽" % (n, bk, md), persist=False)
        try:
            if self._store is None:
                raise RuntimeError("历史数据库未打开")
            # 单独记录，不替换正在运行的真实局，也不生成购买事件。
            session = self._store.start_run("simulation", n, "gui")
            session.log("运势模拟：模拟刷取 %d 次 → 书签 %d 抽 · 奖牌 %d 抽" % (n, bk, md))
            session.finish(fake, "completed")
            if not session.finished or session.recording_error:
                raise RuntimeError(session.recording_error or "最终记录未保存")
            history_page = getattr(self, "_history_page", None)
            if history_page is not None and self.stack.currentWidget() is history_page:
                history_page.reload()
        except Exception as error:
            self._append_log("[!] 模拟结果保存失败，可继续查看本次结算：%s" % error)
        SettlementDialog(self, fake, stopped=False, virtual=True)

    def _toggle_pin(self, on):
        """钉住 (窗口置顶), 仅简洁模式生效: 回完整模式时自动解除。
        用 Win32 SetWindowPos 而非 setWindowFlag —— 后者重建原生窗口,
        会导致整窗和任务栏图标闪烁 (2026-09-21 用户反馈)。"""
        self._compact_pin = on
        self.btn_pin.setIcon(self._tool_icon("pin", C_ERR if on else C_DIM))
        self.btn_pin.setStyleSheet("color:#D64553; background:#FDECEE;" if on
                                   else "color:#7C8494;")
        self.btn_pin.setToolTip("取消钉住" if on else "钉在桌面最上层 (仅简洁模式生效)")
        self._apply_topmost(on)

    def _apply_topmost(self, on):
        if sys.platform == "win32":
            import ctypes
            user32 = ctypes.windll.user32
            # 64 位下 HWND 常量 (-1/-2) 必须按 c_void_p 传, 否则被截断导致置顶不生效
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            user32.SetWindowPos.restype = ctypes.c_bool
            after = ctypes.c_void_p(-1) if on else ctypes.c_void_p(-2)
            SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
            user32.SetWindowPos(ctypes.c_void_p(int(self.winId())), after,
                                0, 0, 0, 0, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
        else:
            self.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, on)
            self.show()

    def _toggle_compact(self):
        cur = self.geometry()
        if self._compact:
            # 简洁 → 完整: 恢复完整模式的上次位置 (简洁模式的移动互不影响)
            self._compact = False
            self.stack.setCurrentIndex(0)
            if getattr(self, "_compact_pin", False):
                self._compact_pin = False
                self.btn_pin.blockSignals(True)
                self.btn_pin.setChecked(False)
                self.btn_pin.blockSignals(False)
                self.btn_pin.setIcon(self._tool_icon("pin"))
                self.btn_pin.setStyleSheet("color:#7C8494;")
                self.btn_pin.setToolTip("钉在桌面最上层 (仅简洁模式生效)")
                self._apply_topmost(False)
            self.setMinimumSize(880, 560)
            self.setMaximumSize(16777215, 16777215)   # 解除固定尺寸
            if self._geom_normal is not None:
                self.setGeometry(self._geom_normal)
            else:
                self.resize(1000, 620)
            self._scroll_bottom(self.txt_log)
        else:
            self._geom_normal = cur          # 记住完整模式的位置
            self._compact = True
            self.stack.setCurrentIndex(1)
            self.setFixedSize(250, 360 if self._is_running else 160)
            self._scroll_bottom(self.txt_log_c)

    def _start_custom_compact(self):
        raw = self.ent_count_c.text().strip()
        if not (raw.isdigit() and int(raw) > 0):
            self._append_log("[!] 请输入有效的刷取次数")
            return
        self._start_run(int(raw))

    def closeEvent(self, event):
        if self._is_running:
            self._closing = True
            self._stop()
            event.ignore()  # 等 worker 收尾落盘，避免 daemon 被退出直接截断
            return
        if self._store is not None:
            self._store.close()
            self._store = None
        self._env_timer.stop()
        self._stat_timer.stop()
        self._hint_timer.stop()
        event.accept()

    def _toggle_debug(self):
        vis = not self.debug_box.isVisible()
        self.debug_box.setVisible(vis)
        self.btn_debug.setIcon(self._tool_icon("chevron_down" if vis else "chevron_right"))
        if vis and not self._compact:
            self.stack.widget(0).layout().activate()
            self.resize(self.width(), max(self.height(), self.minimumSizeHint().height()))

    def _record_log(self, line):
        if self._active_session is not None:
            self._active_session.log(line)
            return
        if self._store is not None:
            saved = self._store.log(line, self._active_session)
            if not saved and not self._record_error_notified:
                self._record_error_notified = True
                self.bridge.log_sig.emit("[!] 日志写入失败: " + self._store.last_error)
        self.bridge.log_sig.emit(line)

    def _receive_log(self, line):
        self._append_log(line, persist=False)

    def _append_log(self, line, persist=True):
        if persist and self._store is not None:
            if not self._store.log(line, self._active_session) and not self._record_error_notified:
                self._record_error_notified = True
                self._append_log("[!] 日志写入失败: " + self._store.last_error, persist=False)
        color = "#3A4150"
        if line.startswith("[X]") or "Traceback" in line:
            color = C_ERR
        elif line.startswith("[!]") or "失败" in line:
            color = C_WARN
        elif line.startswith("[ok]") or "✓" in line:
            color = C_OK
        elif "友情点数" in line and (line.startswith("★") or "已购买" in line):
            color = C_TEXT
        elif line.startswith("★") or "已购买" in line or "结算" in line:
            color = C_GOLD
        elif line.startswith("[stop]") or line.startswith("─") or line.startswith("="):
            color = "#B9BFCB"
        rendered = ('<span style="color:#B9BFCB;">[%s]</span> '
                '<span style="color:%s;">%s</span>' % (time.strftime("%H:%M:%S"), color,
                                                          html.escape(line).replace("\n", "<br>")))
        for tb in (self.txt_log, self.txt_log_c):
            scrollbar = tb.verticalScrollBar()
            position = scrollbar.value()
            following = position == scrollbar.maximum()
            tb.appendHtml(rendered)
            # 阅读旧日志时保留位置；停在底端时才跟随新内容。
            # 此处不排队滚动，避免用户随后上翻又被延迟回调拉回。
            if following:
                scrollbar.setValue(scrollbar.maximum())
            else:
                scrollbar.setValue(position)

    def _open_logs(self):
        directory = (self._store.root if self._store is not None else paths.data_root()) / 'logs'
        try:
            directory.mkdir(parents=True, exist_ok=True)
            opened = QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(directory)))
        except OSError:
            opened = False
        if not opened:
            QtWidgets.QMessageBox.warning(self, "打开日志文件夹", "无法打开日志文件夹，请在设置中查看完整路径。")

    def _open_history(self):
        if self._store is None:
            QtWidgets.QMessageBox.warning(self, "刷取历史", "历史数据未能初始化，暂时无法读取记录。")
            return
        if self._compact:
            self._toggle_compact()
        page = getattr(self, "_history_page", None)
        if page is None:
            page = HistoryPage(self, self._store)
            self._history_page = page
            page.back_requested.connect(self._return_to_shop)
            page.stop_requested.connect(self._stop)
            self.stack.addWidget(page)
        else:
            page.reload()
        self._sync_history_state()
        self.stack.setCurrentWidget(page)

    def _return_to_shop(self):
        self.stack.setCurrentIndex(0)

    def _sync_history_state(self):
        page = getattr(self, "_history_page", None)
        if page is not None:
            page.set_running(self._is_running, self._stopped_by_user)

    def _show_history_details(self, run_id):
        self._open_history()
        page = getattr(self, "_history_page", None)
        if page is not None:
            page.show_record(run_id)

    def _clear_logs(self):
        if self._is_running or self._store is None:
            return
        files = self._store.cleanup_candidates()
        if not files:
            QtWidgets.QMessageBox.information(self, "清理日志", "没有可清理的旧日志或截图。")
            return
        size = 0
        for file in files:
            try:
                size += file.stat().st_size
            except FileNotFoundError:
                continue
        from gui.history_ui import format_size
        answer = QtWidgets.QMessageBox.question(
            self, "清理旧日志和截图", "将直接删除 %d 个旧日志/截图文件，共 %s。\n此操作不可恢复。\n\n"
            "保留刷取历史、旧统计文件、当前程序日志和运行中的记录。\n\n继续清理吗?"
            % (len(files), format_size(size)), QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
            QtWidgets.QMessageBox.No)
        if answer != QtWidgets.QMessageBox.Yes:
            return
        moved, failed = self._store.cleanup(self._delete_log_file)
        if moved:
            self._append_log("[ok] 已清理 %d 个旧日志/截图文件" % len(moved))
        if failed:
            self._append_log("[!] %d 个文件未能删除，已保留原文件。" % len(failed))
            QtWidgets.QMessageBox.warning(self, "部分文件未清理", "%d 个文件未能删除，已保留原文件。" % len(failed))
        history_page = getattr(self, "_history_page", None)
        if history_page is not None and self.stack.currentWidget() is history_page:
            history_page.reload()

    @staticmethod
    def _delete_log_file(file):
        file.unlink()

    def _set_running(self, running):
        self._is_running = running
        self._sync_history_state()
        state = not running
        for b in self.btn_presets:
            b.setEnabled(state)
        self.btn_start.setEnabled(state)
        self.btn_dry.setEnabled(state)
        self.btn_stop.setEnabled(running)
        self.btn_c_run.setEnabled(state)
        for b in self.btn_c_presets:
            b.setEnabled(state)
        self.btn_c_stop.setEnabled(running)
        # 简洁模式双面板切换 (如正处于简洁模式); 固定尺寸不可调整
        self.c_idle.setVisible(not running)
        self.c_run.setVisible(running)
        if self._compact:
            self.setFixedSize(250, 360 if running else 160)

    def _set_run_chip(self, text, color=C_DIM):
        self.lbl_run.set_status(text, color)
        self._sync_history_state()
        compact_text = {"助手待机中": "待机", "助手运行中": "运行中",
                        "助手停止中 ...": "停止中", "助手已停止": "已停止",
                        "助手已完成": "已完成"}.get(text, text)
        self.lbl_c_run.set_status(compact_text, color)

    # ------------------------------------------------------------ 启动/停止

    def _start_custom(self):
        raw = self.ent_count.text().strip()
        if not (raw.isdigit() and int(raw) > 0):
            self._append_log("[!] 请输入有效的刷取次数")
            return
        self._start_run(int(raw))

    def _start_run(self, count):
        issue = self._last_env[2] if self._last_env else None
        if issue and issue[0] in ("请选择 MuMu 设备", "未找到 MuMu", "缺少 ADB", "缺少 MuMu 设备"):
            self._append_log("[!] " + issue[1])
            self._check_env_bg()
            return
        if not self._env_ok and not issue:
            self._append_log("[!] 提醒: 模拟器/游戏未就绪, 将尝试自行启动 (可能需要 1~4 分钟)")
        dialog = ConfirmDialog(self, count, fast_mode=bool(self._cfg.get("fast_mode", True)))
        if dialog.exec() != QtWidgets.QDialog.Accepted:
            self._append_log("[ ] 已取消")
            return
        buy_friend = dialog.buy_friend_result
        if buy_friend and not self._confirm_friend_purchase():
            self._append_log("[ ] 已取消，请重新选择刷取选项")
            return
        self._cfg["fast_mode"] = dialog.fast_mode_result
        self._cfg.pop("buy_friend", None)
        try:
            save_config(self._cfg)
        except OSError as error:
            self._append_log("[!] 本次选项已应用，但未能保存到设置: %s" % error)
        self._spawn(count, dry_run=False, buy_friend=buy_friend)

    def _confirm_friend_purchase(self):
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle("确认刷取友情点数")
        dialog.setIcon(QtWidgets.QMessageBox.Warning)
        dialog.setText("你勾选了“购买友情点数”。")
        dialog.setInformativeText("友情点数通常不需要专门刷取，购买会额外消耗大量金币。\n\n"
                                  "每份 50 点需要 18,000 金币。\n\n"
                                  "确认仍需要刷取友情点数吗？")
        cancel = dialog.addButton("返回检查", QtWidgets.QMessageBox.RejectRole)
        proceed = dialog.addButton("仍然刷取", QtWidgets.QMessageBox.AcceptRole)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        return dialog.clickedButton() is proceed

    def _start_dry(self):
        self._spawn(0, dry_run=True)

    def _spawn(self, count, dry_run, buy_friend=False):
        if self._is_running:
            return
        self._running_real = not dry_run
        self._set_running(True)
        self._progress_target = max(1, count)
        self._last_found = (0, 0)
        self._update_friendship(0, buy_friend and not dry_run)
        self.progress_c.set_progress(0, self._progress_target, animate=False)
        self._stopped_by_user = False
        self._stop_event = threading.Event()
        self._set_run_chip("正在检查 MuMu", C_DIM)
        t = threading.Thread(target=self._worker,
                             args=(count, dry_run, self._stop_event, buy_friend), daemon=True)
        t.start()
        self.worker = t

    def _on_shop_ready(self, stop_event):
        if not self._is_running or self._stop_event is not stop_event or stop_event.is_set():
            return
        self._set_run_chip("助手运行中", C_OK)
        if not self._compact and self._cfg.get("auto_compact", True):
            self._toggle_compact()

    def _restore_full_mode(self):
        if self._compact and not self._closing:
            self._toggle_compact()

    def _stop(self):
        if self._is_running and not self._stopped_by_user:
            self._stopped_by_user = True
            self._stop_event.set()       # bot 尚未创建时也能记住停止请求
            if self.bot is not None:
                self.bot.request_stop()
            self._set_run_chip("助手停止中 ...", C_WARN)
            self._append_log("[stop] 停止请求已发出, 等当前动作完成后结算 ...")

    # ------------------------------------------------------------ worker

    def _worker(self, count, dry_run, stop_event, buy_friend=False):
        bot = None
        dev = None
        session = getattr(self, "_active_session", None)
        status, reason, payload = "failed", "", None
        try:
            if stop_event.is_set():
                raise BotStopped()
            dev = Device(index=self._cfg.get("mumu_index"), log=self._log,
                         mumu_dir=self._cfg.get("mumu_dir") or None)
            dev.stop_event = stop_event
            if stop_event.is_set():
                raise BotStopped()
            # 枚举并校验路径与所选设备后才创建记录。
            store = getattr(self, "_store", None)
            if session is None and store is not None:
                session = store.start_run("dry_run" if dry_run else "real", count,
                                          "gui", self.bridge.log_sig.emit)
                self._active_session = session
            if not dev.is_running():
                if stop_event.is_set():
                    raise BotStopped()
                self._log("[!] 模拟器未启动, 尝试自行启动 (最长等待 4 分钟) ...")
                if not dev.launch():
                    if stop_event.is_set():
                        raise BotStopped()
                    reason = "模拟器启动失败"
                    self._log("[X] " + reason)
                    return
            if stop_event.is_set():
                raise BotStopped()
            if not dev.connect():
                if stop_event.is_set():
                    raise BotStopped()
                reason = "adb 连接失败"
                self._log("[X] " + reason)
                return
            if stop_event.is_set():
                raise BotStopped()
            cfg = {"dry_run": dry_run,
                   "session": session,
                   "ref_enabled": self.var_ref.isChecked(),
                   "buy_friend": bool(buy_friend) and not dry_run,
                   "fast_mode": bool(self._cfg.get("fast_mode", True)),
                   "max_refresh": max(1, count)}
            bot = BookmarkBot(dev, str(paths.points_file()), cfg=cfg, log=self._log,
                              on_game_up=lambda: self.bridge.env_sig.emit((True, True, None)))
            self.bot = bot

            if dry_run:
                if stop_event.is_set():
                    raise BotStopped()
                self._log("=" * 56)
                self._log("DRY-RUN 自检: 只验证识别链路, 不真买不刷新")
                if not bot.ensure_ready():
                    reason = "无法进入秘密商店"
                    self._log("[X] " + reason)
                    return
                if stop_event.is_set():
                    raise BotStopped()
                if not bot.snap("gui_dryrun"):
                    reason = "识别自检截图失败"
                    self._log("[X] " + reason)
                    bot.save_anomaly("dryrun_capture_fail")
                    return
                region = bot.p["region"]["商店_找色搜索区"]
                detected = list(bot.iter_targets(region))
                for t in bot.cfg["targets"]:
                    if stop_event.is_set():
                        raise BotStopped()
                    hits = [position for name, position in detected if name == t]
                    if hits:
                        for h in hits:
                            btn = bot._locate_button(h[1])
                            self._log("     发现 %-14s @%s  按钮%s 可买=%s" %
                                      (t, h, btn, bot._button_available(*btn) if btn else False))
                    else:
                        self._log("     %-14s 未检出" % t)
                self._log("[ok] dry-run 完成, 未发生任何购买/刷新")
                status = "completed"
                return

            bot.on_run_ready = lambda: self.bridge.shop_ready_sig.emit(stop_event)
            bot.run()
            status = getattr(bot, "end_status", "completed")
            reason = getattr(bot, "end_reason", "")
        except BotStopped:
            status = "stopped"
            self._log("[stop] 用户停止")
        except MuMuError as error:
            if stop_event.is_set():
                status = "stopped"
                self._log("[stop] 用户停止")
            else:
                reason = str(error)
                self._log("[X] " + reason)
        except Exception as e:                      # worker 线程兜底, 防静默死亡
            reason = repr(e)
            self._log("[X] 运行异常: %s\n%s" % (reason, traceback.format_exc()))
            if bot is not None and hasattr(bot, "save_anomaly"):
                bot.save_anomaly("worker_error")
        finally:
            if dev is not None:
                try:
                    dev.close()
                except Exception as error:
                    self._log("[!] 截图接口释放失败: %s" % error)
            stats = bot.stats.as_dict() if bot is not None and hasattr(bot, "stats") else None
            finalize = getattr(bot, 'finish_diagnostics', None)
            if callable(finalize):
                finalize(status, reason)
            if session is not None:
                session.finish(stats, status, reason)
            if stats and not dry_run:
                payload = dict(stats, end_status=status, end_reason=reason)
            self.bot = None
            self.bridge.done_sig.emit(payload)

    # ------------------------------------------------------------ 实时统计

    def _update_friendship(self, points, enabled):
        icon = (paths.resource_root() / "gui/icons/friend.png").as_posix()
        for label in (self.lbl_friend, self.lbl_c_friend):
            label.setText('<img src="%s" width="16" height="16"> 友情点数  <b>%s 点</b>' %
                          (icon, format(points, ",")))
            label.setVisible(bool(enabled))

    def _update_stats(self, snapshot=None):
        if snapshot is None:
            bot = self.bot
            if bot is None:
                return
            s = bot.stats
            target = bot.cfg.get("max_refresh", 0)
        else:
            # worker 完成时可能已清空 self.bot, 用结算快照同步最后一帧显示。
            s = SimpleNamespace(refreshes=snapshot.get("refreshes", 0),
                                found=snapshot.get("found", {}),
                                buy_friend=snapshot.get("buy_friend", False),
                                spent_gold=snapshot.get("spent_gold", 0),
                                spent_diamond=snapshot.get("spent_diamond", 0),
                                t0=time.time() - snapshot.get("minutes", 0) * 60)
            target = self._progress_target
        n = s.refreshes
        bk = s.found.get("mul_誓约书签", 0)
        md = s.found.get("mul_神秘奖牌", 0)
        friendship = s.found.get(FRIEND_TARGET, 0) * FRIEND_AMOUNT
        self._update_friendship(friendship, getattr(s, "buy_friend", False))
        for current, previous, label in zip((bk, md), self._last_found, (self.lbl_bk, self.lbl_md)):
            if current > previous:
                label.flash()
        self._last_found = (bk, md)
        # 产出 (书签/奖牌同尺寸; 概率括号跟在抽数后, 深色小字; 小字为个数+期望)
        if n:
            self.lbl_bk.setText('%d 抽 <span style="color:#1A1F2B; font-size:13px;">(%.1f%%)</span>'
                                % (bk, bk * 100.0 / n))
            self.lbl_bk_sub.setText("%d 个 · 期望 4%%" % (bk * PER_BOOKMARK))
            self.lbl_md.setText('%d 抽 <span style="color:#1A1F2B; font-size:13px;">(%.1f%%)</span>'
                                % (md, md * 100.0 / n))
            self.lbl_md_sub.setText("%d 个 · 期望 1%%" % (md * PER_MEDAL))
        else:
            self.lbl_bk.setText("%d 抽" % bk)
            self.lbl_bk_sub.setText("%d 个 · 期望 4%%" % (bk * PER_BOOKMARK))
            self.lbl_md.setText("%d 抽" % md)
            self.lbl_md_sub.setText("%d 个 · 期望 1%%" % (md * PER_MEDAL))
        # 消耗 (带图标)
        ico = (paths.resource_root() / "gui" / "icons")
        gem, gold = (ico / "gem.png").as_posix(), (ico / "gold.png").as_posix()
        self.lbl_cost.setText(
            '<img src="%s" width="14" height="14"> 天空石 %d' % (gem, s.spent_diamond))
        self.lbl_cost_sub.setText(
            '<img src="%s" width="12" height="12"> 金币 %s'
            % (gold, format(s.spent_gold, ",")))
        # 进度 (含目标) + 欧非评价 (按刷数修正两项波动，再计算综合百分位)
        self._progress_target = target
        self.lbl_prog.setText("已刷 %d / %d 次" % (n, target))
        self.lbl_prog_sub.setText("%.1f 分钟" % ((time.time() - s.t0) / 60))
        self.progress_c.set_progress(n, target)
        lk = luck(n, bk, md)
        self._display_luck(lk)
        # 简洁模式状态行 (图标纵向排布)
        self.lbl_c_prog.setText("%d/%d" % (n, target))
        self.lbl_c_gem.setText(str(s.spent_diamond))
        self.lbl_c_gold.setText(format(s.spent_gold, ","))
        self.lbl_c_md.setText(("%d 抽 (%.1f%%)" % (md, md * 100.0 / n)) if n else "%d 抽" % md)
        self.lbl_c_bk.setText(("%d 抽 (%.1f%%)" % (bk, bk * 100.0 / n)) if n else "%d 抽" % bk)

    def _display_luck(self, lk):
        self._last_luck = lk
        self.lbl_luck_gate.setText(lk["gate"])
        for label in (self.lbl_luck, self.lbl_c_luck):
            label.set_extreme(lk["tier"] if lk["rated"] else "")
        if lk["rated"]:
            # 档位文本为主体 (大/粗/带色); 百分位小字括号仅在「运势显示百分比」开启时出现
            pct_s = ('<span style="font-size:11px; color:#9AA0AC;"> (%s)</span>'
                     % fmt_pct(lk["pct"])) if self._cfg.get("show_luck_pct", False) else ""
            self.lbl_luck.setText(
                '<span style="font-size:17px; font-weight:700; color:%s;">%s</span>%s'
                % (lk["color"], lk["tier"], pct_s))
            self.lbl_luck_sub.setText("")
            cpct = (' <span style="font-size:10px; color:#9AA0AC;">(%s)</span>'
                    % fmt_pct(lk["pct"])) if self._cfg.get("show_luck_pct", False) else ""
            self.lbl_c_luck.setText(
                '<span style="font-size:14px; font-weight:700; color:%s;">%s</span>%s'
                % (lk["color"], lk["tier"], cpct))
        else:
            self.lbl_luck.setText("样本过少")
            self.lbl_luck_sub.setText("")
            self.lbl_c_luck.setText("样本过少")
            self.lbl_c_luck.setStyleSheet("color:#9AA0AC;")

    # ------------------------------------------------------------ 结束/环境

    def _on_done(self, stats_dict):
        was_real = self._running_real
        self._running_real = False
        self._set_running(False)
        if stats_dict:
            self._update_stats(stats_dict)
        stopped = self._stopped_by_user or bool(stats_dict and stats_dict.get("end_status") == "stopped")
        if stopped:
            self._set_run_chip("助手已停止", C_WARN)
        elif stats_dict and stats_dict.get("end_status") == "failed":
            self._set_run_chip("助手异常结束", C_ERR)
        elif stats_dict is None:
            self._set_run_chip("助手待机中")
        else:
            self._set_run_chip("助手已完成", C_OK)
        if self._closing:
            self._active_session = None
            self.close()
            return
        if was_real and (not stats_dict or stats_dict.get("end_status") == "failed"
                         or stats_dict.get("end_reason") or stats_dict.get("stop_cause")):
            self._restore_full_mode()
        history_page = getattr(self, "_history_page", None)
        if history_page is not None and self.stack.currentWidget() is history_page:
            history_page.reload()
        if stats_dict:
            QtWidgets.QApplication.alert(self)   # 任务栏闪烁 (系统默认橙色), 提醒完成
            SettlementDialog(self, stats_dict, stopped=stopped)
            self._restore_full_mode()
            self._append_log("─" * 48)
            self._append_log("运行结束: 刷 %d 次, 书签 %d 抽, 奖牌 %d 抽" %
                             (stats_dict.get("refreshes", 0),
                              stats_dict.get("found", {}).get("mul_誓约书签", 0),
                              stats_dict.get("found", {}).get("mul_神秘奖牌", 0)) +
                             (", 友情点数 %s 点" % format(stats_dict.get("found", {}).get(FRIEND_TARGET, 0) * FRIEND_AMOUNT, ",")
                              if stats_dict.get("buy_friend") or stats_dict.get("found", {}).get(FRIEND_TARGET, 0) else ""))
        self._active_session = None

    def _show_env_hint(self, text):
        self.lbl_refresh_hint.setText(text)
        self.lbl_refresh_hint.show()
        self._hint_timer.stop()

    def _check_env_bg(self, feedback=False):
        if self._is_running:
            if feedback:
                self._show_env_hint("助手运行中, 暂不检测")
                self._hint_timer.start(2000)
            return
        if feedback:
            self._show_env_hint("检测中 ...")
        threading.Thread(target=self._check_env, daemon=True).start()

    def _check_env(self):
        emu, game = False, False
        issue = None
        index, directory = self._cfg.get("mumu_index"), self._cfg.get("mumu_dir") or None
        try:
            dev = Device(index=index, log=lambda *_: None, mumu_dir=directory)
            if dev.is_running():
                emu = dev.connect()
                if emu:
                    game = GAME_PKG in (dev.foreground_package() or "")
                else:
                    issue = ("ADB 连接失败", "MuMu 已启动，ADB 连接失败。请检查模拟器后重新检测。")
        except MuMuError as error:
            issue = (error.status, str(error))
        except Exception as error:
            issue = ("检测失败", "MuMu 环境检测失败（%s）。" % type(error).__name__)
        if (index, directory) == (self._cfg.get("mumu_index"), self._cfg.get("mumu_dir") or None):
            self.bridge.env_sig.emit((emu, game, issue))

    def _apply_env(self, emu_game):
        emu, game, issue = emu_game
        self._env_ok = emu and game
        emu_label = "模拟器" if emu else "模拟器离线"
        game_label = "游戏" if game else "游戏未在前台"
        compact_label = "游戏" if game else "未在前台"
        if issue:
            emu_label, game_label, compact_label = issue[0], "游戏状态未知", issue[0]
        self.lbl_env_emu.set_status(emu_label, C_OK if emu else C_ERR)
        self.lbl_env_game.set_status(game_label, C_OK if game else C_ERR)
        self.lbl_c_env.set_status(compact_label, C_OK if game else C_ERR)
        # 手动检测的灰字反馈: 结果落地后 1.2s 收起
        if self.lbl_refresh_hint.isVisible():
            self._hint_timer.start(1200)
        # 周期检测: 仅在状态变化时输出日志, 避免刷屏
        if self._last_env != emu_game:
            self._last_env = emu_game
            self._append_log("─" * 48)
            if issue:
                self._append_log("[!] " + issue[1])
            elif emu and game:
                self._append_log("环境就绪, 可以开始刷取")
            else:
                miss = []
                if not emu:
                    miss.append("模拟器未启动")
                if not game:
                    miss.append("游戏未在前台")
                self._append_log("[!] 环境状态: %s。可直接开始刷取，助手会自动启动模拟器和游戏。"
                                 % "、".join(miss))


def selftest():
    """打包产物自检: 运势计算 + 资源加载 + UI 构建。"""
    from bot.vision import load_points
    p = load_points(str(paths.points_file()))
    assert "xy" in p and "mul" in p and "region" in p, "点数字典加载不完整"
    assert len(p.get("cmp", {}).get("cmp_每日签到", [])) == 10, "每日签到锚点缺失"
    tpl = paths.templates_dir()
    need = ["bookmark.png", "medal.png", "friend.png", "lobby.png", "disconnect.png"]
    missing = [n for n in need if not (tpl / n).exists()]
    assert not missing, "模板缺失: %s" % missing
    assert abs(luck(100, 8, 0)["pct"] - 82.81) < .01, "综合运势计算不符合新版口径"
    assert 49 < luck(19000, 760, 190)["pct"] < 52, "大样本运势计算异常"
    assert abs(luck_single(50, 0, .01)["pct"] - 50 * .99 ** 50) < 1e-8
    _selftest_log("Luck percentile checks passed")

    _selftest_log("Resources ready; creating QApplication")
    qtapp = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    qtapp.setStyleSheet(QSS)
    _selftest_log("Creating App")
    win = App(selftest=True)
    _selftest_log("App ready")
    assert len(win.findChildren(InfoButton)) == 2, "仅在完整界面与简洁模式保留运势说明图标"
    assert win.var_ref.toolTip() == HOVER_HELP["友情点数"]
    assert win.btn_dry.toolTip() == HOVER_HELP["识别自检"]
    assert win.btn_history.accessibleName() == "刷取历史", "历史入口缺失"
    settings = SettingsDialog(win, {"start_compact": True, "auto_compact": False})
    assert settings.var_luck_pct.toolTip() == HOVER_HELP["运势百分比"]
    assert settings.var_start_compact.isChecked() and not settings.var_auto_compact.isChecked()
    settings._save()
    confirm = ConfirmDialog(win, 100)
    assert confirm.fast_mode_result, "快速刷取应默认开启"
    assert not confirm.var_buy_friend.icon().isNull(), "友情点数图标缺失"
    assert not confirm.buy_friend_result, "友情点数购买应默认关闭"
    confirm.var_buy_friend.setChecked(True)
    assert confirm.buy_friend_result, "开始确认未读取友情点数购买选择"
    confirm.var_fast_mode.setChecked(False)
    assert not confirm.fast_mode_result, "开始确认未读取快速刷取选择"
    confirm.close()
    from bot.fast_vision import load_assets
    assert load_assets().button.shape == (33, 160), "快速刷取资源缺失"
    assert not settings.btn_clear_logs.isEnabled(), "自检模式不应清理真实日志"
    settings.close()
    win._cfg["start_compact"] = True
    win._apply_startup_mode()
    assert win._compact and not win._is_running and win.worker is None, "简洁启动状态异常"
    win._toggle_compact()
    _selftest_log("Help entries and compact-start preference ready")
    wizard = OnboardingDialog(win)
    assert wizard.stack.count() == 8, "引导页数量异常"
    for index in range(2, 7):
        labels = wizard.stack.widget(index).findChildren(QtWidgets.QLabel)
        assert any(label.pixmap() is not None and not label.pixmap().isNull()
                   for label in labels), "引导截图缺失: %d" % index
    wizard.close()
    _selftest_log("Onboarding pages and images ready")
    import tempfile
    from bot.records import DataStore
    with tempfile.TemporaryDirectory(prefix="e7-history-selftest-") as directory:
        store = DataStore(directory)
        try:
            session = store.start_run("real", 100, "selftest")
            session.finish({"refreshes": 100, "found": {"mul_誓约书签": 4, "mul_神秘奖牌": 1}}, "completed")
            simulation = store.start_run("simulation", 200, "selftest")
            simulation.finish({"refreshes": 200, "found": {"mul_誓约书签": 8, "mul_神秘奖牌": 2}}, "completed")
            win._store = store
            win._open_history()
            history = win._history_page
            assert not history.isWindow() and history.window() is win, "历史页未嵌入主窗口"
            assert win.stack.currentWidget() is history, "历史入口未切换页面"
            assert not history.simulation.isChecked() and history.record_list.count() == 1, "模拟记录默认关闭失败"
            assert history.values["refreshes"].text() == "100 次", "历史累计错误"
            assert history.recent.currentData() == 500 and history.stack.currentWidget() is history.summary_page
            history.simulation.setChecked(True)
            assert history.record_list.count() == 2, "模拟记录显示失败"
            assert history.values["refreshes"].text() == "300 次", "模拟累计错误"
            history.record_list.setCurrentRow(0)
            assert history.detail_panel is not None, "内嵌详情失败"
            history.btn_back.click()
            assert win.stack.currentIndex() == 0, "历史页无法返回刷取"
            win.stack.removeWidget(history)
            history.deleteLater()
            win._history_page = None
            win._store = None
        finally:
            store.close()
    _selftest_log("Isolated history database and UI ready")
    native_result = {}
    native_worker = None
    if "--native-capture" in sys.argv:
        def check_native_capture():
            device = None
            try:
                cfg = load_config()
                device = Device(index=cfg.get("mumu_index"), mumu_dir=cfg.get("mumu_dir") or None,
                                log=lambda line: None)
                assert device.is_running() and device.connect(), "模拟器未就绪"
                assert device.start_fast_capture(), "原生截图未启用"
                for _ in range(5):
                    image = device.screenshot()
                    assert image is not None and image.size == (1280, 720) and device.fast_capture_active, "原生截图失败"
                from bot.fast_vision import load_assets, SkyReader
                sky = SkyReader(load_assets()).read(image)
                assert sky is not None, "打包后的天空石字形识别未通过"
                capture = device._native_capture
                device.close()
                assert not capture.handle, "原生句柄未释放"
                native_result.update(passed=True, captures=5, handle_closed=True, sky_read=sky)
            except BaseException as error:
                native_result.update(passed=False, error=repr(error))
            finally:
                if device is not None:
                    device.close()
        native_worker = threading.Thread(target=check_native_capture, daemon=True)
        native_worker.start()
    win.show()
    QtCore.QTimer.singleShot(1500, qtapp.quit)
    qtapp.exec()
    if native_worker is not None:
        native_worker.join(20)
        result_file = paths.data_dir() / "native-capture-selftest.json"
        result_file.write_text(json.dumps(native_result, ensure_ascii=False, indent=2), encoding="utf-8")
        _selftest_log("Native capture check: %s" % native_result)
        assert not native_worker.is_alive() and native_result.get("passed"), native_result
    _selftest_log("Event loop finished")
    out = paths.app_root() / "selftest_ok.txt"
    out.write_text("ok %s %s  (UI+points+templates+luck 验证通过)"
                   % (VERSION, time.strftime("%Y-%m-%d %H:%M:%S")), encoding="utf-8")
    if _SELFTEST_LOG is not None:
        faulthandler.cancel_dump_traceback_later()
        _selftest_log("Selftest passed")
    return 0


def main():
    if "--selftest" in sys.argv:
        return selftest()
    qtapp = QtWidgets.QApplication(sys.argv)
    qtapp.setStyleSheet(QSS)
    win = App()
    win.show()
    sys.exit(qtapp.exec())


if __name__ == "__main__":
    main()
