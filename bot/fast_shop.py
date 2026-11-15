"""与普通刷取共用购买、恢复、统计的快速刷取步骤。"""
import time

import numpy as np

from .fast_vision import (load_assets, SkyReader, TopGate, ViewportGate, ncc,
                          TOP_REGIONS, BOTTOM_REGIONS, TOP_CENTERS, BOTTOM_CENTERS,
                          BOTTOM_SWIPE)
from .timing import measured, stage
from .waiting import ResponseWait
from .network import NetworkRestart

BUY_POPUP = "cmp_国服神秘商店购买1"
REFRESH_POPUP = "cmp_国服神秘商店购买确认"


class FastFlowError(Exception):
    """本轮快速判断未完成，需要先恢复商店并核对刷新结果。"""

    def __init__(self, message, reason=None):
        super().__init__(message)
        self.reason = reason or message


class FastShop:
    def __init__(self, bot):
        self.bot = bot
        self.assets = load_assets()
        self.reader = SkyReader(self.assets)
        self.top_gate = TopGate(self.assets)
        self.upper_gate = ViewportGate(self.assets, upper=True)
        self.lower_gate = ViewportGate(self.assets)
        self.balance = None
        self.pending = None
        self._pending_wait = None
        self.old_top = None
        self.old_bottom = None
        self.purchased = set()
        self.top_extra = False
        self.purchase_context = None
        self.expected_targets = {}
        self._capture_source = None

    def activate(self, reconnect=False):
        if reconnect:
            self.bot.dev.start_fast_capture(retry=True)
        else:
            self.bot.dev.start_fast_capture()
        wait = ResponseWait(self.bot.log, self.bot.cfg["result_timeout"], "商店画面与天空石数量")
        while wait.waiting():
            image = self.snap(wait=wait)
            if self.bot.shop_ready():
                self.balance = self.reader.read(image)
                if self.balance is not None:
                    return True
            self.bot._pause(.1)
        raise FastFlowError("持续未能确认商店画面与天空石数量")

    def observe_refresh(self):
        """只使用有效的新帧；收尾时提交已确认的天空石消耗。"""
        pending = self.pending
        if pending is None or not pending["paid"] or self.bot.v.img is None:
            return
        if self.reader.read(self.bot.v.img) == pending["before"] - 3:
            self._record_refresh(pending["before"] - 3, True)

    def _record_refresh(self, balance, paid):
        if self.pending is None:
            return
        self.bot.stats.refreshes += 1
        if paid:
            self.bot.stats.spent_diamond += 3
        self.balance = balance
        self.pending = None
        reset_network = getattr(self.bot, '_reset_network_recovery', None)
        if callable(reset_network):
            reset_network()
        self.bot._persist_stats()
        self.bot.log("[refresh] 第 %d 次完成  [进度] 书签%d 奖牌%d 金币-%d 天空石-%d" %
                     (self.bot.stats.refreshes,
                      self.bot.stats.found.get("mul_誓约书签", 0),
                      self.bot.stats.found.get("mul_神秘奖牌", 0),
                      self.bot.stats.spent_gold, self.bot.stats.spent_diamond))

    def _sync_sampling(self):
        """换来源后重新积累稳定帧；仅按取图耗时适配 ADB 的采样间隔。"""
        source = self.bot._frame_source
        gates = (self.top_gate, self.upper_gate, self.lower_gate)
        if source != self._capture_source:
            for gate in gates:
                gate.reset()
            self._capture_source = source
        gap = (.20 if source[0] == "native" else
               min(2., max(.20, self.bot._capture_seconds + .25)))
        for gate in gates:
            gate.max_gap = gap

    def snap(self, wait=None):
        if not self.bot.snap():
            raise FastFlowError("截图失败，当前画面已作废")
        if self.bot.v.img.size != (1280, 720):
            raise FastFlowError("快速刷取需要 1280×720 画面，当前截图尺寸不符")
        if not self.bot._resolve_network(wait or self._pending_wait):
            if self.bot._network_prompt() is not None:
                raise NetworkRestart("网络响应仍未恢复，转入游戏页面恢复")
            raise FastFlowError("网络等待后尚未取得可读取的画面")
        self.observe_refresh()
        if self.bot.v.img.size != (1280, 720):
            raise FastFlowError("快速刷取需要 1280×720 画面，当前截图尺寸不符")
        self._sync_sampling()
        return self.bot.v.img

    @measured("stages", "refresh", when=lambda self, *a, **kw: self.pending is not None)
    def confirm_pending(self, timeout=None):
        self.observe_refresh()
        if self.pending is None:
            return
        if self._pending_wait is None:
            self._pending_wait = ResponseWait(self.bot.log,
                self.bot.cfg["result_timeout"] if timeout is None else timeout, "刷新结果")
        while self.pending is not None:
            self.bot._check_stop()
            if not self.pending["paid"]:
                raise FastFlowError("免费刷新结果尚未确认")
            if not self._pending_wait.waiting():
                raise FastFlowError("已发送刷新确认，天空石数量变化尚未确认")
            self.bot._pause(.04)
            self.snap(wait=self._pending_wait)

    def changed_unpurchased_row(self, image):
        """对比同一商品位，排除售罄与尚未加载的旧图造成的假变化。"""
        current = np.asarray(image.convert("L"))
        old = np.asarray(self.old_top.convert("L"))
        # old_top 可能采于提前识别时刻；只有前两件已经被确认加载完成。
        if any(slot not in self.purchased and
               ncc(current[y + 5:y + 85, 553:647], old[y + 15:y + 75, 563:637]) < .88
               for slot, y in enumerate((95, 240), 1)):
            return True
        if self.old_bottom is None:
            return False
        # 下半屏末帧取于所有购买之后；第3、4件与新顶屏的第3、4件对应。
        bottom = np.asarray(self.old_bottom.convert("L"))
        return any(ncc(current[top - 79:top + 1, 553:647],
                       bottom[lower - 69:lower - 9, 563:637]) < .88
                   for top, lower in zip(TOP_CENTERS[2:], BOTTOM_CENTERS[:2]))

    def scan_stock(self):
        with stage("scan_upper"):
            # 只在完整扫描开始、无待确认交易时重试接口，不打断购买或刷新核对。
            if (not self.bot.dev.fast_capture_active and self.pending is None
                    and self.bot._pending_purchase is None and self.bot.shop_ready()):
                self.bot.dev.start_fast_capture(retry=True)
            self.bot._scroll_offset = 0
            image = self.snap()
            self.old_top = image.copy()
            self.old_bottom = None
            self.purchased.clear()
            self.expected_targets.clear()
            self.top_extra = False
            for slot in (1, 2):
                self.buy_slot(slot, upper=True)
            if self.top_extra:
                for slot in (3, 4):
                    self.buy_slot(slot, upper=True)
        self.scroll_bottom()
        self.confirm_pending()
        with stage("scan_lower"):
            self.bot._scroll_offset = 290
            for slot in (3, 4, 5, 6):
                self.buy_slot(slot, upper=False)
            self.old_bottom = self.bot.v.img.copy()

    def _hit(self, region, center, expected=None):
        for name, pos in self.bot.iter_targets(region):
            if expected is not None and name != expected:
                continue
            button = self.bot._locate_button(pos[1])
            if button and abs(button[1] - center) <= 20 and self.bot._button_available(*button):
                return name, pos, button
        return None

    def buy_slot(self, slot, upper):
        if slot in self.purchased:
            return
        index = slot - 1 if upper else slot - 3
        regions = TOP_REGIONS if upper else BOTTOM_REGIONS
        centers = TOP_CENTERS if upper else BOTTOM_CENTERS
        region, center = regions[index], centers[index]
        self.snap()
        if not self.bot.shop_ready():
            raise FastFlowError("扫描时商店被遮挡")
        targets = list(self.bot.iter_targets(region))
        hit = targets[0] if targets else None
        if hit is None and slot in self.expected_targets:
            deadline = time.monotonic() + 3
            while hit is None and time.monotonic() < deadline:
                self.bot._pause(.04)
                network_elapsed = self.bot._network_elapsed
                self.snap()
                deadline += self.bot._network_elapsed - network_elapsed
                if self.bot.shop_ready():
                    hit = self._hit(region, center, self.expected_targets[slot])
            if hit is None:
                raise FastFlowError("点击前补查已发现第%d件目标，后续画面尚未重新确认" % slot)
        if hit is None:
            self._reference(region, center, self.upper_gate if upper else self.lower_gate)
            return
        name = hit[0]
        badge = np.asarray(self.bot.v.img.convert("L"))[center - 32:center + 1, 1088:1112]
        zero = ncc(badge, self.assets.count_zero)
        one = ncc(badge, self.assets.count_one)
        if zero > .95 and zero - one > .15:
            return
        with stage("purchase"):
            self.bot._pause(1)
            gate = self.upper_gate if upper else self.lower_gate
            gate.reset()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                network_elapsed = self.bot._network_elapsed
                image = self.snap()
                deadline += self.bot._network_elapsed - network_elapsed
                if gate.update(image, self.bot.shop_ready(), time.monotonic()):
                    hit = self._hit(region, center, name)
                    if hit is not None:
                        self.confirm_pending()
                        # confirm_pending 可能取了新图，点击坐标须来自它的当前画面。
                        hit = self._hit(region, center, name)
                        if hit is not None:
                            break
                self.bot._pause(.04)
            else:
                raise FastFlowError("等待后未确认目标和同排按钮")
            name, pos, button = hit
            # 在弹窗压暗背景之前搜索同屏其他目标；第三、四件随后逐行重定位。
            for visible_index, (visible, visible_center) in enumerate(zip(regions, centers)):
                found = self._hit(visible, visible_center)
                if found is not None:
                    physical_slot = visible_index + (1 if upper else 3)
                    self.expected_targets[physical_slot] = found[0]
            if upper:
                self.top_extra = True
            self.purchase_context = {"name": name, "region": region, "center": center}
            try:
                self.bot.log("★ %s %s → 按钮%s" % (name, self.bot._row_label(pos[1]), button))
                if not self.bot._buy(name, pos, button, region):
                    raise FastFlowError("购买未完成")
            finally:
                self.purchase_context = None
            # 共享 _buy 已用新截图确认原商品行售罄，并且只记账一次。
            self.purchased.add(slot)
            self.bot._pause(.25)

    def _reference(self, region, center, gate):
        if not self.bot.cfg.get("ref_enabled"):
            return
        if self.bot.v.find_template("friend", region=region) is None:
            return
        badge = np.asarray(self.bot.v.img.convert("L"))[center - 32:center + 1, 1088:1112]
        zero, one = ncc(badge, self.assets.count_zero), ncc(badge, self.assets.count_one)
        if zero > .95 and zero - one > .15:
            return
        # 参照也可能在刷新动画早期被识别；等同排按钮稳定后再开窗。
        self.bot._pause(1)
        gate.reset()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            network_elapsed = self.bot._network_elapsed
            image = self.snap()
            deadline += self.bot._network_elapsed - network_elapsed
            if gate.update(image, self.bot.shop_ready(), time.monotonic()):
                self.confirm_pending()
                if not self.bot.shop_ready():
                    gate.reset()
                    continue
                pos = self.bot.v.find_template("friend", region=region)
                button = self.bot._locate_button(pos[1]) if pos else None
                if button and abs(button[1] - center) <= 20 and self.bot._button_available(*button):
                    self.bot._ref_validate(pos)
                    return
            self.bot._pause(.04)
        if not self.bot.shop_ready():
            raise FastFlowError("友情点数参照前商店画面不可扫描")
        self.bot.log("[ref] 友情点数参照或按钮尚未确认，跳过本次验证")

    def open_purchase(self, name, pos, button):
        """只补点商品入口一次；付款仍由共享核心发送一次。"""
        self.bot.dev.tap(*button)
        started = time.monotonic()
        retried = False
        context = self.purchase_context
        wait = ResponseWait(self.bot.log, self.bot.cfg["result_timeout"], "购买确认弹窗")
        while wait.waiting():
            self.snap(wait=wait)
            if self.bot.v.cmp(BUY_POPUP) is not None:
                return True
            if (not retried and time.monotonic() - started >= .65
                    and self.bot.shop_ready()):
                hit = self._hit(context["region"], context["center"], name)
                if hit is not None:
                    self.bot.dev.tap(*hit[2])
                    retried = True
                    self.bot.log("[buy] 购买窗未出现，重新定位后补点入口")
            self.bot._pause(.05)
        return False

    @measured("stages", "scroll")
    def scroll_bottom(self):
        sx, sy, ex, ey, duration = BOTTOM_SWIPE
        if not self.bot.dev.swipe(sx, sy, ex, ey, ms=duration):
            self.bot._check_stop()
            raise FastFlowError("下滑指令未完成")
        self.lower_gate.reset()
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            network_elapsed = self.bot._network_elapsed
            image = self.snap()
            deadline += self.bot._network_elapsed - network_elapsed
            if self.lower_gate.update(image, self.bot.shop_ready(), time.monotonic()):
                return
            self.bot._pause(.04)
        if not self.bot.shop_ready():
            raise FastFlowError("下滑核对时商店画面不可扫描，等待页面恢复", reason="shop_unavailable")
        raise FastFlowError("下滑后商品列表位置仍未到位", reason="scroll_position")

    def refresh(self):
        self.confirm_pending()
        self._pending_wait = None
        before = self.balance
        if not self.bot.tap("商店_立即更新"):
            self.bot._check_stop()
            raise FastFlowError("刷新入口未完成")
        self.top_gate.reset()
        self.upper_gate.reset()
        wait = ResponseWait(self.bot.log, self.bot.cfg["result_timeout"], "刷新确认窗口或免费刷新结果")
        while wait.waiting():
            image = self.snap(wait=wait)
            if self.bot.v.cmp(REFRESH_POPUP) is not None:
                break
            clear = self.bot.shop_ready()
            if (self.upper_gate.update(image, clear, time.monotonic())
                    and self.reader.read(image) == before
                    and self.changed_unpurchased_row(image)):
                self.pending = {"paid": False, "before": before}
                self._record_refresh(before, False)
                self.bot.log("[refresh] 已确认免费刷新，本次未消耗天空石")
                return True
            self.bot._pause(.04)
        else:
            raise FastFlowError("刷新确认窗口或免费刷新结果未确认")
        self.pending = {"paid": True, "before": before}
        self._pending_wait = ResponseWait(self.bot.log, self.bot.cfg["result_timeout"], "刷新结果")
        if not self.bot.tap("商店_刷新弹窗_确认"):
            self.bot._check_stop()
            raise FastFlowError("刷新确认指令未完成")
        while self._pending_wait.waiting():
            image = self.snap(wait=self._pending_wait)
            debit_seen = self.pending is None
            if self.top_gate.ready(image, self.old_top, self.bot.shop_ready(), debit_seen, time.monotonic()):
                return True
            self.bot._pause(.04)
        raise FastFlowError("未确认新列表的前两件商品")
