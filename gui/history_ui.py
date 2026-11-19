"""刷取历史：左栏导航、内嵌详情和轻量绘制的趋势图。"""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from PySide6 import QtCore, QtGui, QtWidgets
from bot.history import record_evaluation, record_stats, record_status
from bot.luck import fmt_pct
from bot import paths


def item_icon(name, size=22, parent=None):
    pixmap = QtGui.QPixmap(str(paths.resource_root() / "gui" / "icons" / name))
    if pixmap.isNull():
        return None
    label = QtWidgets.QLabel(parent)
    label.setFixedSize(size, size)
    label.setPixmap(pixmap.scaled(size, size, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation))
    return label


class ResultMetric(QtWidgets.QWidget):
    """结果数字及其说明，共用于结算、历史详情与汇总。"""

    def __init__(self, caption, icon=None, primary=False, color="#232833", parent=None):
        super().__init__(parent)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Preferred)
        self.setMinimumWidth(1)
        self.column = QtWidgets.QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(6)
        heading = QtWidgets.QHBoxLayout()
        heading.setSpacing(6)
        if icon:
            image = item_icon(icon, 22 if primary else 16, self)
            if image is not None:
                heading.addWidget(image)
        self.caption = QtWidgets.QLabel(caption)
        self.caption.setStyleSheet("font-size:%dpx; font-weight:%d; color:#697487;" %
                                  (14 if primary else 12, 600 if primary else 400))
        self.caption.setMinimumHeight(22 if primary else 16)
        heading.addWidget(self.caption)
        heading.addStretch(1)
        self.column.addLayout(heading)
        self.value = QtWidgets.QLabel("—")
        self.value.setStyleSheet("font-size:%dpx; font-weight:600; color:%s;" % (28 if primary else 17, color))
        self.value.setWordWrap(True)
        if primary:
            self.value.setMinimumHeight(40)
        self.column.addWidget(self.value)
        self.note = QtWidgets.QLabel()
        self.note.setStyleSheet("font-size:12px; color:#8792A2;")
        self.note.setWordWrap(True)
        self.column.addWidget(self.note)
        self.column.addStretch(1)


def format_size(size):
    unit, divisor = ("MiB", 1048576) if size >= 1048576 else ("KiB", 1024) if size >= 1024 else ("B", 1)
    return "%.2f %s" % (size / divisor, unit)


def time_text(value):
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError):
        return "—"


def rate_text(count, refreshes):
    if not refreshes:
        return "—"
    return "%s%%" % (Decimal(count) * 100 / Decimal(refreshes)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class ChoiceButton(QtWidgets.QPushButton):
    """保持筛选 API，绘制统一细线箭头，不使用系统下拉框装饰。"""
    currentIndexChanged = QtCore.Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._items, self._index = [], -1
        self._menu = QtWidgets.QMenu(self)
        self._group = QtGui.QActionGroup(self)
        self._group.setExclusive(True)
        self.setFixedSize(116, 34)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setStyleSheet("QPushButton { background:white; border:1px solid #DFE6F0; border-radius:7px;"
                           "padding:0 30px 0 12px; text-align:left; font-size:12px; }"
                           "QPushButton:hover { background:#F5FAFE; border-color:#B9DDF1; }")
        self._menu.setStyleSheet("QMenu { background:white; border:1px solid #DFE6F0; border-radius:6px; padding:5px; }"
                                "QMenu::item { padding:8px 18px; border-radius:4px; color:#4B5565; }"
                                "QMenu::item:selected { background:#EAF5FC; color:#168BD1; }")
        self.clicked.connect(self._popup)

    def addItem(self, text, data):
        index = len(self._items)
        action = self._menu.addAction(text)
        action.setCheckable(True)
        self._group.addAction(action)
        action.triggered.connect(lambda checked=False, i=index: self.setCurrentIndex(i))
        self._items.append((text, data, action))
        if self._index < 0:
            self.setCurrentIndex(0)

    def currentData(self):
        return self._items[self._index][1] if self._index >= 0 else None

    def clear(self):
        self._menu.clear()
        self._items.clear()
        self._index = -1
        self.setText("")

    def setCurrentIndex(self, index):
        if index == self._index or not 0 <= index < len(self._items):
            return
        self._index = index
        text, data, action = self._items[index]
        self.setText(text)
        action.setChecked(True)
        self.currentIndexChanged.emit(index)

    def _popup(self):
        self._menu.setMinimumWidth(self.width())
        self._menu.popup(self.mapToGlobal(QtCore.QPoint(0, self.height() + 4)))

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor("#7C8494"), 1.5, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
        x, y = self.width() - 18, self.height() / 2
        path = QtGui.QPainterPath(QtCore.QPointF(x - 4, y - 2))
        path.lineTo(x, y + 2)
        path.lineTo(x + 4, y - 2)
        painter.drawPath(path)


class HistoryDelegate(QtWidgets.QStyledItemDelegate):
    def paint(self, painter, option, index):
        record = index.data(QtCore.Qt.UserRole)
        if not record:
            return
        painter.save()
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        rect = option.rect.adjusted(0, 3, -1, -3)
        selected = bool(option.state & QtWidgets.QStyle.State_Selected)
        if selected or option.state & QtWidgets.QStyle.State_MouseOver:
            painter.setBrush(QtGui.QColor("#EAF5FC" if selected else "#F0F5FA"))
            painter.setPen(QtCore.Qt.NoPen)
            painter.drawRoundedRect(rect, 7, 7)
        left = rect.left() + 12
        font = option.font
        font.setPixelSize(13)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(QtGui.QColor("#697487"))
        painter.drawText(QtCore.QRect(left, rect.top() + 9, rect.width() - 24, 18), time_text(record["started_at"]))
        font.setPixelSize(18)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QtGui.QColor("#232833"))
        painter.drawText(QtCore.QRect(left, rect.top() + 34, 120, 23), "%s 刷" % format(record["refreshes"], ","))
        font.setPixelSize(12)
        font.setBold(False)
        painter.setFont(font)
        if record["status"] == "interrupted":
            status_color = "#B08748"
        elif record["status"] == "failed" or record.get("error"):
            status_color = "#C46A70"
        elif record["mode"] == "simulation":
            status_color = "#5B85B4"
        else:
            status_color = "#6E917F"
        painter.setPen(QtGui.QColor(status_color))
        status = ("模拟" + (" · " + record_status(record) if record["status"] not in ("completed", "stopped") or record.get("error") else "")) if record["mode"] == "simulation" else record_status(record)
        painter.drawText(rect.adjusted(12, 36, -12, -25), QtCore.Qt.AlignRight | QtCore.Qt.AlignTop, status)
        rating = record_evaluation(record)[0]["total"]
        font.setPixelSize(15)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QtGui.QColor(rating["color"] if rating["rated"] else "#9AA0AC"))
        text = "%s  %s" % (rating["tier"], fmt_pct(rating["pct"])) if rating["rated"] else "样本过少"
        painter.drawText(QtCore.QRect(left, rect.top() + 65, rect.width() - 24, 23), text)
        painter.restore()


class LuckChart(QtWidgets.QWidget):
    BANDS = ((85, 100, "#FFF3DE"), (60, 85, "#FFF8EB"), (40, 60, "#F6F6F7"),
             (15, 40, "#EAF2FB"), (0, 15, "#E9EDF9"))

    def __init__(self, parent=None):
        super().__init__(parent)
        self.points = []
        self._hover_index = None
        self.show_single = self.show_recent = True
        self.setMinimumHeight(220)
        self.setMouseTracking(True)

    def set_points(self, points):
        self.points = points
        self._hover_index = None
        self.update()

    def _plot(self):
        return QtCore.QRectF(32, 16, max(1, self.width() - 48), max(1, self.height() - 56))

    def _point(self, index, pct):
        rect = self._plot()
        x = rect.center().x() if len(self.points) == 1 else rect.left() + rect.width() * index / max(1, len(self.points) - 1)
        return QtCore.QPointF(x, rect.bottom() - rect.height() * max(0, min(100, pct)) / 100)

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        font = self.font()
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        rect = self._plot()
        for low, high, background in self.BANDS:
            top = rect.bottom() - high * rect.height() / 100
            height = (high - low) * rect.height() / 100
            painter.fillRect(QtCore.QRectF(rect.left(), top, rect.width(), height), QtGui.QColor(background))
        for title, low, high, color in (("欧", 60, 100, "#B07909"),
                                        ("平", 40, 60, "#737C8B"), ("非", 0, 40, "#4B7DB9")):
            top = rect.bottom() - high * rect.height() / 100
            height = (high - low) * rect.height() / 100
            painter.setPen(QtGui.QColor(color))
            painter.drawText(QtCore.QRectF(0, top + height / 2 - 10, 22, 20), QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, title)
        for pct in (40, 60):
            y = rect.bottom() - pct * rect.height() / 100
            painter.setPen(QtGui.QPen(QtGui.QColor("#C9D4E0"), 1, QtCore.Qt.DashLine))
            painter.drawLine(QtCore.QPointF(rect.left(), y), QtCore.QPointF(rect.right(), y))
        font.setPixelSize(11)
        font.setBold(False)
        painter.setFont(font)
        if not self.points:
            painter.setPen(QtGui.QColor("#9AA0AC"))
            painter.drawText(rect, QtCore.Qt.AlignCenter, "暂无运势记录")
            return
        for key, color, visible in (("single", "#D18D20", self.show_single), ("recent", "#1E9FE8", self.show_recent)):
            if not visible:
                continue
            path, connected, locations = QtGui.QPainterPath(), False, []
            for index, point in enumerate(self.points):
                rating = point[key]
                if not rating["rated"]:
                    connected = False
                    continue
                position = self._point(index, rating["pct"])
                path.lineTo(position) if connected else path.moveTo(position)
                connected = True
                locations.append((index, position, rating))
            painter.setPen(QtGui.QPen(QtGui.QColor(color), 2.6 if key == "recent" else 1.6,
                                     QtCore.Qt.SolidLine if key == "recent" else QtCore.Qt.DashLine))
            painter.setBrush(QtCore.Qt.NoBrush)
            painter.drawPath(path)
            for index, position, rating in locations:
                extreme = self.extreme_color(rating)
                latest = index == len(self.points) - 1
                if len(self.points) > 50 and not extreme and not latest and index != self._hover_index:
                    continue
                marker = QtGui.QColor(extreme or color)
                if extreme:
                    glow = QtGui.QRadialGradient(position, 12)
                    center = QtGui.QColor(marker)
                    center.setAlpha(115)
                    edge = QtGui.QColor(marker)
                    edge.setAlpha(0)
                    glow.setColorAt(0, center)
                    glow.setColorAt(1, edge)
                    painter.setPen(QtCore.Qt.NoPen)
                    painter.setBrush(glow)
                    painter.drawEllipse(position, 12, 12)
                    ring = QtGui.QColor(marker)
                    ring.setAlpha(115)
                    painter.setPen(QtGui.QPen(ring, 1))
                    painter.setBrush(QtCore.Qt.NoBrush)
                    painter.drawEllipse(position, 6.5, 6.5)
                painter.setPen(QtGui.QPen(marker, 1.5))
                painter.setBrush(marker if key == "recent" else QtGui.QColor("white"))
                radius = 4 if extreme or latest else 2.8
                painter.drawEllipse(position, radius, radius)
        if self._hover_index is not None:
            x = self._point(self._hover_index, 50).x()
            painter.setPen(QtGui.QPen(QtGui.QColor("#A9B9C9"), 1, QtCore.Qt.DotLine))
            painter.drawLine(QtCore.QPointF(x, rect.top()), QtCore.QPointF(x, rect.bottom()))
        painter.setPen(QtGui.QColor("#9AA0AC"))
        painter.drawText(QtCore.QRectF(rect.left(), rect.bottom() + 10, rect.width(), 18),
                         QtCore.Qt.AlignLeft, time_text(self.points[0]["started_at"])[5:])
        if len(self.points) > 1:
            painter.drawText(QtCore.QRectF(rect.left(), rect.bottom() + 10, rect.width(), 18),
                             QtCore.Qt.AlignRight, time_text(self.points[-1]["started_at"])[5:])
        if not any(p[key]["rated"] for p in self.points for key in ("single", "recent")):
            painter.drawText(rect, QtCore.Qt.AlignCenter, "不足 25 刷，暂不评价运势")

    def tooltip_text(self, index):
        point = self.points[index]
        values = []
        for key, name, visible in (("single", "单局", self.show_single), ("recent", "近期", self.show_recent)):
            if not visible:
                continue
            rating = point[key]
            values.append("%s：%s" % (name, "%s %s" % (rating["tier"], fmt_pct(rating["pct"])) if rating["rated"] else "样本过少"))
            if key == "recent":
                sample = point["recent_sample"]
                values.append("截至本局结束 · 最近 %s 刷，实际 %s 刷 · 书签 %d 抽 · 奖牌 %d 抽" % (
                    format(sample["target"], ","), format(sample["refreshes"], ","), sample["bookmarks"], sample["medals"]))
                if sample["expanded"]:
                    values.append("旧记录无法拆分，已纳入完整边界局")
                elif sample["refreshes"] < sample["target"]:
                    values.append("当前范围内样本不足")
        return "%s · %s · %s 刷\n%s" % (time_text(point["started_at"]), "模拟" if point["mode"] == "simulation" else "真实",
                                           format(point["refreshes"], ","), "\n".join(values))

    @staticmethod
    def extreme_color(rating):
        if not rating["rated"]:
            return None
        return {"超级大欧皇": "#D99A12", "超级大非酋": "#8954D6"}.get(rating["tier"])

    def mouseMoveEvent(self, event):
        rect = self._plot()
        if self.points and (self.show_single or self.show_recent) and rect.contains(event.position()):
            index = round((event.position().x() - rect.left()) / rect.width() * (len(self.points) - 1))
            if self._hover_index != index:
                self._hover_index = index
                self.update()
            QtWidgets.QToolTip.showText(event.globalPosition().toPoint(), self.tooltip_text(index), self)
        else:
            self._hover_index = None
            self.update()
            QtWidgets.QToolTip.hideText()

    def leaveEvent(self, event):
        QtWidgets.QToolTip.hideText()
        self._hover_index = None
        self.update()
        super().leaveEvent(event)


class HistoryPage(QtWidgets.QWidget):
    PAGE_SIZE = 50
    back_requested = QtCore.Signal()
    stop_requested = QtCore.Signal()

    def __init__(self, parent, store, button_class, luck_class, panel_class,
                 icon_button_class, back_icon):
        super().__init__(parent)
        FeedbackButton, LuckLabel = button_class, luck_class
        self._panel_class = panel_class
        self._store, self._page, self._selected_id = store, 0, None
        self.setObjectName("historyPage")
        self.setAutoFillBackground(True)
        palette = self.palette()
        palette.setColor(QtGui.QPalette.Window, QtGui.QColor("white"))
        self.setPalette(palette)
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        header_widget = QtWidgets.QWidget()
        top = QtWidgets.QHBoxLayout(header_widget)
        top.setContentsMargins(24, 18, 24, 18)
        top.setSpacing(12)
        self.btn_back = icon_button_class(back_icon, "返回刷取")
        self.btn_back.clicked.connect(self.back_requested)
        top.addWidget(self.btn_back)
        title = QtWidgets.QLabel("刷取历史")
        title.setStyleSheet("font-size:20px; font-weight:600;")
        top.addWidget(title)
        top.addStretch(1)
        self.period = ChoiceButton()
        for text, days in (("全部", 0), ("最近 7 天", 7), ("最近 30 天", 30)):
            self.period.addItem(text, days)
        top.addWidget(self.period)
        self.simulation = QtWidgets.QCheckBox("显示模拟记录")
        self.simulation.setToolTip("开启后，模拟记录参与列表、汇总、近期运势和趋势图；消耗包含模拟估算。")
        top.addWidget(self.simulation)
        self.abnormal = QtWidgets.QCheckBox("显示异常记录")
        self.abnormal.setToolTip("异常记录仅供查看，不参与汇总、近期运势和趋势图。")
        top.addWidget(self.abnormal)
        refresh = FeedbackButton("刷新")
        refresh.setObjectName("flat")
        refresh.setFixedSize(62, 34)
        refresh.clicked.connect(self.reload)
        top.addWidget(refresh)
        root.addWidget(header_widget)
        body = QtWidgets.QHBoxLayout()
        body.setSpacing(0)
        side = QtWidgets.QWidget()
        side.setFixedWidth(250)
        side.setStyleSheet("QWidget#historySide { background:#F8FAFD; border-right:1px solid #E8EEF5; }")
        side.setObjectName("historySide")
        side_lay = QtWidgets.QVBoxLayout(side)
        side_lay.setContentsMargins(16, 18, 16, 18)
        side_lay.setSpacing(14)
        self.btn_summary = FeedbackButton("汇总")
        self.btn_summary.setCheckable(True)
        self.btn_summary.setChecked(True)
        self.btn_summary.setFixedHeight(58)
        self.btn_summary.setStyleSheet("QPushButton { text-align:left; padding:8px 16px; font-size:19px; font-weight:700;"
                                      "background:white; border:1px solid #CBDDEC; border-radius:8px; color:#354C63; }"
                                      "QPushButton:hover { background:#F0F7FD; border-color:#91C9E9; }"
                                      "QPushButton:checked { background:#E5F3FC; border:1px solid #8EC8EB; color:#168BD1; }")
        self.btn_summary.clicked.connect(self.show_summary)
        side_lay.addWidget(self.btn_summary)
        caption = QtWidgets.QLabel("刷取记录")
        caption.setStyleSheet("font-size:14px; font-weight:600; color:#697487; padding-left:12px;")
        side_lay.addWidget(caption)
        self.record_list = QtWidgets.QListWidget()
        self.record_list.setItemDelegate(HistoryDelegate(self.record_list))
        self.record_list.setMouseTracking(True)
        self.record_list.setVerticalScrollMode(QtWidgets.QAbstractItemView.ScrollPerPixel)
        self.record_list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.record_list.setStyleSheet("QListWidget { background:transparent; border:none; outline:none; }"
                                      "QListWidget::item { border:none; }")
        self.record_list.currentItemChanged.connect(self._selection_changed)
        side_lay.addWidget(self.record_list, 1)
        self.page_label = QtWidgets.QLabel()
        self.page_label.setStyleSheet("font-size:11px; color:#9AA0AC;")
        self.page_label.setAlignment(QtCore.Qt.AlignCenter)
        side_lay.addWidget(self.page_label)
        page_row = QtWidgets.QHBoxLayout()
        self.btn_prev, self.btn_next = FeedbackButton("上一页"), FeedbackButton("下一页")
        for button in (self.btn_prev, self.btn_next):
            button.setObjectName("ghost")
            button.setFixedHeight(30)
            page_row.addWidget(button)
        self.btn_prev.clicked.connect(lambda: self._turn_page(-1))
        self.btn_next.clicked.connect(lambda: self._turn_page(1))
        side_lay.addLayout(page_row)
        self.run_controls = QtWidgets.QWidget()
        run_row = QtWidgets.QVBoxLayout(self.run_controls)
        run_row.setContentsMargins(0, 6, 0, 0)
        run_row.setSpacing(8)
        self.run_status = QtWidgets.QLabel()
        self.run_status.setStyleSheet("font-size:12px; color:#6E917F;")
        self.run_status.setAlignment(QtCore.Qt.AlignCenter)
        run_row.addWidget(self.run_status)
        self.btn_stop = FeedbackButton("停止刷取")
        self.btn_stop.setObjectName("danger")
        self.btn_stop.setFixedHeight(34)
        self.btn_stop.clicked.connect(self.stop_requested)
        run_row.addWidget(self.btn_stop)
        self.run_controls.hide()
        side_lay.addWidget(self.run_controls)
        body.addWidget(side)
        scroll = QtWidgets.QScrollArea()
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        content = QtWidgets.QWidget()
        palette = content.palette()
        palette.setColor(QtGui.QPalette.Window, QtGui.QColor("white"))
        content.setPalette(palette)
        content.setAutoFillBackground(True)
        content_lay = QtWidgets.QVBoxLayout(content)
        content_lay.setContentsMargins(28, 22, 28, 22)
        content_lay.setSpacing(10)
        self.stack = QtWidgets.QStackedWidget()
        self.summary_page = QtWidgets.QWidget()
        self.detail_page = QtWidgets.QWidget()
        self.detail_layout = QtWidgets.QVBoxLayout(self.detail_page)
        self.detail_layout.setContentsMargins(0, 0, 0, 0)
        self.btn_delete = FeedbackButton("删除本局记录")
        self.btn_delete.setObjectName("ghost")
        self.btn_delete.setFixedHeight(32)
        self.btn_delete.setStyleSheet("QPushButton { color:#B5656C; padding:4px 12px; }"
                                     "QPushButton:hover { background:#FFF1F2; color:#B04C56; }")
        self.btn_delete.setEnabled(False)
        self.btn_delete.clicked.connect(self._delete_selected)
        footer = QtWidgets.QHBoxLayout()
        footer.addStretch(1)
        footer.addWidget(self.btn_delete)
        self.detail_layout.addLayout(footer)
        self.detail_layout.addStretch(1)
        self.detail_panel = None
        self.stack.addWidget(self.summary_page)
        self.stack.addWidget(self.detail_page)
        content_lay.addWidget(self.stack)
        self.notice = QtWidgets.QLabel()
        self.notice.setStyleSheet("font-size:12px; color:#9AA0AC;")
        self.notice.setWordWrap(True)
        content_lay.addWidget(self.notice)
        scroll.setWidget(content)
        body.addWidget(scroll, 1)
        root.addLayout(body, 1)
        layout = QtWidgets.QVBoxLayout(self.summary_page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        heading = QtWidgets.QLabel("刷取汇总")
        heading.setStyleSheet("font-size:19px; font-weight:600;")
        layout.addWidget(heading)
        self.summary_note = QtWidgets.QLabel()
        self.summary_note.setStyleSheet("font-size:12px; color:#9AA0AC;")
        self.summary_note.setToolTip("汇总当前筛选范围内正常完成或主动停止的记录。含模拟时，消耗和时长包含估算；异常记录仅供查看。")
        self.summary_note.setWordWrap(True)
        layout.addWidget(self.summary_note)
        self.values = {}
        totals = QtWidgets.QHBoxLayout()
        costs = QtWidgets.QHBoxLayout()
        totals.setSpacing(24)
        costs.setSpacing(24)
        for key, caption, icon, primary in (
                ("refreshes", "总刷取次数", None, True),
                ("bookmarks", "誓约书签", "bookmark.png", True),
                ("medals", "神秘奖牌", "medal.png", True),
                ("diamonds", "天空石消耗", "gem.png", False),
                ("gold", "金币消耗", "gold.png", False),
                ("minutes", "运行时长", None, False)):
            metric = ResultMetric(caption, icon, primary, "#D98E04" if key in ("bookmarks", "medals") else "#232833")
            self.values[key], self.values[key + "_note"] = metric.value, metric.note
            (totals if primary else costs).addWidget(metric, 1)
        layout.addLayout(totals)
        layout.addSpacing(4)
        ratings = QtWidgets.QHBoxLayout()
        ratings.setSpacing(24)
        for key, caption in (("luck", "累计运势"), ("recent", "近期运势")):
            cell = QtWidgets.QVBoxLayout()
            row = QtWidgets.QHBoxLayout()
            label = QtWidgets.QLabel(caption)
            label.setStyleSheet("font-size:14px; font-weight:600; color:#697487;")
            label.setToolTip("将范围内的刷数和产出相加后计算百分位，越高越欧；不足 25 刷不评价。")
            row.addWidget(label)
            row.addStretch(1)
            if key == "recent":
                self.recent = ChoiceButton()
                self.recent.setFixedSize(108, 30)
                for size in (200, 500, 1000):
                    self.recent.addItem("最近 %d 刷" % size, size)
                self.recent.setCurrentIndex(1)
                self.recent.setToolTip("在当前时间筛选范围内，跨局精确累计最近 N 刷；旧数据不足以拆分时纳入完整边界局并注明实际刷数。")
                row.addWidget(self.recent)
            cell.addLayout(row)
            value = LuckLabel("—")
            value.setMinimumHeight(36)
            cell.addWidget(value)
            self.values[key] = value
            ratings.addLayout(cell, 1)
        layout.addLayout(ratings)
        self.recent_note = QtWidgets.QLabel()
        self.recent_note.setStyleSheet("font-size:11px; color:#9AA0AC;")
        self.recent_note.setWordWrap(True)
        layout.addWidget(self.recent_note)
        chart_header = QtWidgets.QHBoxLayout()
        label = QtWidgets.QLabel("运势走势")
        label.setStyleSheet("font-size:14px; font-weight:600; color:#586579;")
        chart_header.addWidget(label)
        chart_header.addStretch(1)
        self.single_line = QtWidgets.QCheckBox("单局 · 虚线")
        self.recent_line = QtWidgets.QCheckBox("近期 · 实线")
        self.single_line.setStyleSheet("color:#C8901A; font-size:12px;")
        self.recent_line.setStyleSheet("color:#168BD1; font-size:12px;")
        for checkbox in (self.single_line, self.recent_line):
            checkbox.setChecked(True)
            checkbox.toggled.connect(self._toggle_lines)
            chart_header.addWidget(checkbox)
        layout.addLayout(chart_header)
        self.chart = LuckChart()
        layout.addWidget(self.chart)
        self.chart_note = QtWidgets.QLabel()
        self.chart_note.setStyleSheet("font-size:11px; color:#9AA0AC;")
        self.chart_note.setWordWrap(True)
        layout.addWidget(self.chart_note)
        line = QtWidgets.QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background:#E8EEF5; border:none;")
        layout.addWidget(line)
        layout.addLayout(costs)
        layout.addStretch(1)
        self.period.currentIndexChanged.connect(self._change_filter)
        self.simulation.toggled.connect(self._change_filter)
        self.abnormal.toggled.connect(self._change_filter)
        self.recent.currentIndexChanged.connect(self.reload)
        self.reload()

    def _toggle_lines(self, *_):
        self.chart.show_single = self.single_line.isChecked()
        self.chart.show_recent = self.recent_line.isChecked()
        self.chart.update()

    def set_running(self, running, stopping=False):
        self.run_controls.setVisible(running)
        self.run_status.setText("正在停止…" if stopping else "正在刷取")
        self.btn_stop.setEnabled(running and not stopping)

    def _change_filter(self, *_):
        self._page = 0
        self.reload()

    def _turn_page(self, delta):
        self._page = max(0, self._page + delta)
        self.reload()

    def show_summary(self, *_):
        self._selected_id = None
        self.record_list.setCurrentRow(-1)
        self.btn_summary.setChecked(True)
        self.stack.setCurrentWidget(self.summary_page)

    def _selection_changed(self, item, previous):
        if item is not None:
            self.show_record(item.data(QtCore.Qt.UserRole)["id"])

    def show_record(self, run_id):
        try:
            record = self._store.history_record(run_id)
            if record is None:
                raise ValueError("记录已不可用，请刷新列表。")
            panel = self._panel_class(self, record_stats(record), stopped=record["status"] == "stopped", history=record)
            if self.detail_panel is not None:
                self.detail_layout.removeWidget(self.detail_panel)
                self.detail_panel.hide()
                self.detail_panel.deleteLater()
            self.detail_panel = panel
            self.detail_layout.insertWidget(0, panel)
            self._selected_id = run_id
            self.btn_delete.setEnabled(record['status'] != 'running')
            self.btn_summary.setChecked(False)
            self.stack.setCurrentWidget(self.detail_page)
        except Exception as error:
            self.notice.setText("详情读取失败：%s" % error)

    def _delete_selected(self):
        run_id = self._selected_id
        if run_id is None:
            return
        try:
            record = self._store.history_record(run_id)
        except Exception as error:
            QtWidgets.QMessageBox.warning(self, "读取失败", "未删除记录，请稍后重试。\n\n%s" % error)
            return
        if record is None:
            self._selected_id = None
            self.reload()
            return
        if record['status'] == 'running':
            QtWidgets.QMessageBox.warning(self, "无法删除", "运行中的刷取记录不能删除，请结束任务后重试。")
            return
        if not self._confirm_delete(record):
            return
        try:
            self._store.delete_history(run_id)
        except Exception as error:
            QtWidgets.QMessageBox.warning(
                self, "删除未完成", "记录已保留；部分日志可能已清理，请稍后重试。\n\n%s" % error)
            return
        self._selected_id = None
        if self.detail_panel is not None:
            self.detail_layout.removeWidget(self.detail_panel)
            self.detail_panel.hide()
            self.detail_panel.deleteLater()
            self.detail_panel = None
        self.reload()
        self.notice.setText("已删除该局记录及关联日志。")

    def _confirm_delete(self, record):
        dialog = QtWidgets.QMessageBox(self)
        dialog.setWindowTitle("删除本局记录")
        dialog.setIcon(QtWidgets.QMessageBox.Warning)
        dialog.setText("删除 %s 的 %s 刷记录？" %
                       (time_text(record['started_at']), format(record['refreshes'], ',')))
        dialog.setInformativeText("同时删除本局日志、耗时记录\n及故障截图。\n\n此操作无法恢复。")
        cancel = dialog.addButton("取消", QtWidgets.QMessageBox.RejectRole)
        delete = dialog.addButton("删除记录", QtWidgets.QMessageBox.DestructiveRole)
        delete.setObjectName("danger")
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        return dialog.clickedButton() is delete

    @staticmethod
    def _set_rating(label, rating):
        label.setText("%s  %s" % (rating["tier"], fmt_pct(rating["pct"])) if rating["rated"] else "样本过少")
        label.setStyleSheet("font-size:21px; font-weight:600; color:%s;" % (rating["color"] if rating["rated"] else "#9AA0AC"))
        label.set_extreme(rating["tier"] if rating["rated"] else "")

    def reload(self, *_):
        selected = self._selected_id
        try:
            days, simulated = self.period.currentData(), self.simulation.isChecked()
            result = self._store.history_page(days, self.abnormal.isChecked(), self.PAGE_SIZE, self._page * self.PAGE_SIZE,
                                              include_simulation=simulated)
            pages = max(1, (result["count"] + self.PAGE_SIZE - 1) // self.PAGE_SIZE)
            if self._page >= pages:
                self._page = pages - 1
                return self.reload()
            overview = self._store.history_overview(days, simulated, self.recent.currentData())
            self.record_list.blockSignals(True)
            try:
                self.record_list.clear()
                selected_item = None
                for record in result["rows"]:
                    item = QtWidgets.QListWidgetItem()
                    item.setData(QtCore.Qt.UserRole, record)
                    item.setSizeHint(QtCore.QSize(210, 106))
                    item.setToolTip("书签 %d 抽 · 奖牌 %d 抽 · %s" % (record["bookmarks"], record["medals"], record_status(record)))
                    self.record_list.addItem(item)
                    if record["id"] == selected:
                        selected_item = item
                self.record_list.setCurrentItem(selected_item)
            finally:
                self.record_list.blockSignals(False)
            summary, recent = overview["summary"], overview["recent"]
            self._set_rating(self.values["luck"], summary["evaluation"]["total"])
            self._set_rating(self.values["recent"], recent["evaluation"]["total"])
            self.summary_note.setText("%s · %d 局%s" % (self.period.text(), summary["runs"], " · 含模拟数据" if simulated else ""))
            self.recent_note.setText("近期实际 %s 刷 · 书签 %d 抽 · 奖牌 %d 抽%s" % (
                format(recent["refreshes"], ","), recent["bookmarks"], recent["medals"],
                " · 旧记录无法拆分，已纳入完整边界局" if recent["expanded"] else
                " · 当前范围内样本不足" if recent["refreshes"] < recent["target"] else ""))
            for key, suffix in (("refreshes", " 次"), ("bookmarks", " 抽"), ("medals", " 抽"), ("diamonds", ""), ("gold", "")):
                self.values[key].setText(format(summary[key], ",") + suffix)
            for key, expected in (("bookmarks", "4%"), ("medals", "1%")):
                self.values[key].setText('%s <span style="font-size:16px;">抽</span> '
                                         '<span style="font-size:14px; font-weight:700; color:#697487;">%s</span>' %
                                         (format(summary[key], ","), rate_text(summary[key], summary["refreshes"])))
                self.values[key].setToolTip("实际产出率 = 抽数 ÷ 刷取次数；期望产出率 %s。" % expected)
            self.values["minutes"].setText("%.1f 分钟" % summary["minutes"])
            for key, multiplier in (("bookmarks", 5), ("medals", 50)):
                self.values[key + "_note"].setText("%s 个" % format(summary[key] * multiplier, ","))
            for key in ("refreshes", "diamonds", "gold", "minutes"):
                self.values[key + "_note"].hide()
            self.chart.set_points(overview["trend"])
            self.chart_note.hide()
            self.recent_line.setToolTip("每个节点按截至该局结束的最近 %d 刷计算。%s" % (
                self.recent.currentData(), "记录较多，曲线展示 %d / %d 个节点，汇总覆盖全部记录。" %
                (len(overview["trend"]), summary["runs"]) if summary["runs"] > len(overview["trend"]) else ""))
            self.page_label.setText("%d / %d 页 · %d 条" % (self._page + 1, pages, result["count"]))
            self.btn_prev.setEnabled(self._page > 0)
            self.btn_next.setEnabled(self._page + 1 < pages)
            self.notice.setText("异常记录仅供查看，不计入累计。" if self.abnormal.isChecked() and result["rows"] else
                                "" if result["rows"] else "暂无符合条件的记录。刷取结束或开启模拟显示后可查看。")
            if selected_item:
                self.show_record(selected)
            else:
                self.show_summary()
        except Exception as error:
            self.record_list.clear()
            self.chart.set_points([])
            for key, value in self.values.items():
                value.setText("—" if not key.endswith("_note") else "")
                if hasattr(value, "set_extreme"):
                    value.set_extreme("")
            self.summary_note.setText("")
            self.recent_note.setText("")
            self.btn_prev.setEnabled(False)
            self.btn_next.setEnabled(False)
            self.page_label.setText("")
            self.show_summary()
            self.notice.setText("历史读取失败：%s" % error)
