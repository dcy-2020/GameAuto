"""Cooperative cancellation and monotonic deadlines, with no UI dependencies."""
import threading
import time


class Cancelled(Exception):
    pass


class DeadlineExceeded(Exception):
    pass


class Control:
    def __init__(self, stop=None, deadline=None, clock=time.monotonic):
        self.stop = stop if stop is not None else threading.Event()
        self.deadline = deadline
        self.clock = clock

    def check(self):
        if self.stop.is_set():
            raise Cancelled("用户停止")
        if self.deadline is not None and self.clock() >= self.deadline:
            raise DeadlineExceeded("运行时间超限")

    def remaining(self, maximum):
        self.check()
        return min(maximum, max(0, self.deadline - self.clock())) if self.deadline is not None else maximum

    def wait(self, seconds):
        self.check()
        self.stop.wait(self.remaining(max(0, seconds)))
        self.check()

    def child(self, seconds):
        deadline = self.clock() + seconds
        return Control(self.stop, min(deadline, self.deadline) if self.deadline is not None else deadline, self.clock)
