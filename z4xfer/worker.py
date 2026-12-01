# SPDX-License-Identifier: GPL-2.0-or-later
"""Serial background worker so the GUI never touches USB from two threads."""
import queue
import threading


class Worker:
    """submit(fn, on_done) runs fn() in the worker thread; results are posted to
    self.results as (on_done, result, exception) and delivered by poll() from the
    caller's (GUI) thread."""

    def __init__(self):
        self.jobs = queue.Queue()
        self.results = queue.Queue()
        self.cancel_flag = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def submit(self, fn, on_done=None):
        self.jobs.put((fn, on_done))

    def _run(self):
        while True:
            item = self.jobs.get()
            if item is None:
                return
            fn, on_done = item
            self.cancel_flag.clear()
            try:
                self.results.put((on_done, fn(), None))
            except BaseException as e:      # reported to the UI, never lost
                self.results.put((on_done, None, e))

    def poll(self):
        """Deliver finished jobs; returns number delivered."""
        n = 0
        while True:
            try:
                cb, res, exc = self.results.get_nowait()
            except queue.Empty:
                return n
            n += 1
            if cb:
                cb(res, exc)

    def stop(self):
        self.jobs.put(None)
