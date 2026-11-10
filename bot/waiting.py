"""服务器结果的有限观察窗口；正常结果就绪后由调用方立即结束。"""
import time


class ResponseWait:
    def __init__(self, log, timeout, result):
        self.log = log
        self.timeout = timeout
        self.started = time.monotonic()
        self.deadline = self.started + timeout
        self.result = result
        self.notified = False
        self.countdown_observed = False

    def waiting(self):
        now = time.monotonic()
        if now >= self.deadline:
            return False
        if not self.notified and now - self.started >= 8:
            self.notified = True
            self.log("[!] 游戏响应较慢，继续等待%s" % self.result)
        return True

    def network_countdown(self):
        # 已见倒计时但未见可点击提示时，给 3/5 秒倒计时留一次有限余量。
        if not self.countdown_observed:
            self.countdown_observed = True
            self.deadline = max(self.deadline, time.monotonic() + 10)

    def network_retried(self):
        # 只有明确点击游戏的网络重试后重开观察；普通补截不延长窗口。
        self.started = time.monotonic()
        self.deadline = self.started + self.timeout
        self.notified = False
        self.countdown_observed = False
