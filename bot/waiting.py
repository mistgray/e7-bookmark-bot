"""服务器结果的有限观察窗口；正常结果就绪后由调用方立即结束。"""
import time


class ResponseWait:
    def __init__(self, log, timeout, result):
        self.log = log
        self.started = time.monotonic()
        self.deadline = self.started + timeout
        self.result = result
        self.notified = False

    def waiting(self):
        now = time.monotonic()
        if now >= self.deadline:
            return False
        if not self.notified and now - self.started >= 8:
            self.notified = True
            self.log("[!] 游戏响应较慢，继续等待%s" % self.result)
        return True
