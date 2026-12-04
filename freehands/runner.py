"""The scheduler for an open project, run in one background thread of the terminal page's gateway.

After each of the person's actions the scheduler runs until the work is done or waits for them again. Its
output is kept (the last lines), never printed: the gateway's standard output belongs to the terminal page.
"""

from __future__ import annotations

import collections
import threading
import time

from .scheduler import BUSY, QUOTA, WAITING, Paths, Scheduler
from .store import Store


class Lines:
    """A file-like sink for the scheduler's output that keeps the last lines for the work log."""

    def __init__(self, limit: int = 300):
        self.lines: collections.deque[str] = collections.deque(maxlen=limit)
        self.lock = threading.Lock()

    def write(self, text: str) -> None:
        with self.lock:
            for line in text.splitlines():
                if line.strip():
                    self.lines.append(line)

    def flush(self) -> None:
        pass

    def tail(self, n: int = 40) -> list[str]:
        with self.lock:
            return list(self.lines)[-n:]


class Runner:
    """Runs the scheduler in one background thread. A kick while it runs makes it run once more
    afterwards, so a person's action is never missed."""

    def __init__(self, paths: Paths, autorun: bool = True):
        self.paths, self.autorun = paths, autorun
        self.out = Lines()
        self.lock = threading.Lock()
        self.thread: threading.Thread | None = None
        self.again = False
        self.closing = False
        self.last_code: int | None = None
        self.error = ""
        self.timer: threading.Timer | None = None
        self.scheduler: Scheduler | None = None  # the one running now, so a shutdown can stop it
        self.resume_at: float | None = None  # when the scheduler starts again by itself, after a usage limit
        self.failures = 0  # runs in a row that raised; the next try waits longer each time
        self.retry: threading.Timer | None = None

    RETRY_FIRST, RETRY_MAX = 5.0, 300.0

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def kick(self, force: bool = False) -> None:
        if not (self.autorun or force) or self.closing:
            return
        with self.lock:
            if self.running:
                self.again = True
                return
            self.again = False
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def _loop(self) -> None:
        while True:
            store = None
            try:
                store = Store(self.paths.db)
                paths = Paths(self.paths.home)
                paths.repo = store.config("repo")
                self.scheduler = Scheduler(store, paths, out=self.out)
                if self.closing:
                    return
                self.last_code = self.scheduler.run()
                with self.lock:
                    self.failures = 0
                    if self.retry:
                        self.retry.cancel()
                        self.retry = None
                self.error = "另一个调度器正在这个目录上运行（比如命令行里的 freehands run）。" \
                    if self.last_code == BUSY else ""
                # Work that only waits for an account's usage limit goes on by itself when it comes back, even
                # while something else waits for the person (design 8.6). Never after Ctrl-C or SIGTERM.
                self._resume_later(store.next_resume() if self.last_code in (WAITING, QUOTA) else None)
            except Exception as failure:  # shown to the person; the gateway keeps going
                if not self.closing:
                    self.error = f"{type(failure).__name__}: {failure}"
                    self.out.write(self.error)
                    # Try again by itself: a failure can pass (a busy database, an upgrade raced by another
                    # thread), and the terminal page would otherwise show it until the person happened to act.
                    self._retry_later()
            finally:
                self.scheduler = None
                if store is not None:
                    store.close()
            with self.lock:
                if not self.again or self.closing:
                    return
                self.again = False

    def close(self, timeout: float = 30.0) -> None:
        """Stop the scheduler this runner is running, and wait for its sessions to wind down (design 7.6:
        every harness stops on its cancel flag before the process exits)."""
        self.closing = True
        if self.timer:
            self.timer.cancel()
        if self.retry:
            self.retry.cancel()
        if self.scheduler:
            self.scheduler.stop.set()
        if self.thread:
            self.thread.join(timeout)


    def _resume_later(self, when: float | None) -> None:
        with self.lock:
            if self.timer:
                self.timer.cancel()
            self.timer, self.resume_at = None, when if self.autorun else None
            if self.resume_at:
                self.timer = threading.Timer(max(1.0, self.resume_at - time.time() + 1), self.kick)
                self.timer.daemon = True
                self.timer.start()

    def _retry_later(self) -> None:
        if not self.autorun:
            return
        with self.lock:
            self.failures += 1
            if self.retry:
                self.retry.cancel()
            delay = min(self.RETRY_MAX, self.RETRY_FIRST * 2 ** (self.failures - 1))
            self.retry = threading.Timer(delay, self.kick)
            self.retry.daemon = True
            self.retry.start()
