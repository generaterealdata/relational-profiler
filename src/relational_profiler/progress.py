"""What a run is doing right now: the step, a bar, the time so far and, for a long run, a rough range for the rest.

Every command goes through the same steps, so the bar knows about how far it is. The share of each step was measured
on a few datasets; other data behaves differently, which is why only a range is ever shown ("about 2-3 minutes left").

The bar is drawn on stderr and only for a person to see: not when the output goes to a file, in CI or with -q. In a
Jupyter notebook the same line is updated in place in the cell's output.
"""

from __future__ import annotations

import math
import os
import shutil
import sys
import threading
import time

# step -> (what the user reads, its usual share of the time)
STEPS = {
    "read": ("Reading the data", 28),
    "columns": ("Looking at the columns", 27),
    "links": ("Finding keys and links", 18),
    "orphans": ("Checking the links", 5),
    "totals": ("Checking totals", 2),
    "dates": ("Checking dates", 1),
    "rules": ("Looking for rules", 20),
    "duplicates": ("Looking for duplicates", 3),
    "values": ("Looking for odd values", 12),
    "checks": ("Running your checks", 2),
    "files": ("Writing the rows of the findings", 4),
    "statistics": ("Working out the statistics", 35),
    "rows": ("Comparing the rows", 10),
    "write": ("Writing the pages", 3),
}
LONG_RUN = 30  # seconds: shorter runs show no estimate
FIRST_LOOK = 4  # seconds before a measured estimate is believed
QUIET_START = 0.7  # seconds before anything is drawn: a quick run should not flicker
BAR = 24


def time_range(seconds: float) -> str | None:
    """A rough range around an estimate, never a precise figure: "about 2-3 minutes". None when hardly any is left."""
    low, high = seconds * 0.75, seconds * 1.4
    if high < 15:
        return None
    if high <= 75:
        a, b = max(5, int(low // 10 * 10)), int(math.ceil(high / 10) * 10)
        return f"about {a}-{b} seconds"
    unit, size = ("minutes", 60) if high < 5400 else ("hours", 3600)
    a, b = int(low // size), int(math.ceil(high / size))
    if a == 0:
        return f"up to {b} {unit}"
    return f"about {a}-{b if b > a else a + 1} {unit}"


def clock(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


class Steps:
    """The steps of one run. The modules call start() and part(); a listener shows it: a Bar, or a function that is
    called with one line of text per large table ("Reading orders (about 1,234 rows)"), or nothing."""

    def __init__(self, listener=None, names=tuple(STEPS)):
        self.listener = listener
        self.names = [n for n in STEPS if n in names]
        self.total = sum(STEPS[n][1] for n in self.names) or 1
        self.now: str | None = None
        self.seconds: dict[str, float] = {}  # how long each step took, for measuring
        self._since = time.perf_counter()

    def _bar(self):
        return self.listener if isinstance(self.listener, Bar) else None

    def expect(self, seconds: float) -> None:
        """A first guess of the whole time, from the size of the input."""
        if bar := self._bar():
            bar.guess = seconds

    def start(self, name: str) -> None:
        self._close()
        self.now = name
        if bar := self._bar():
            bar.show(STEPS[name][0], self._share(0), "", self._share(1) - self._share(0))

    def part(self, done: float, total: float, detail: str = "", size: float = 0) -> None:
        """done of total units of this step are finished, and size units (a table, named by detail) are next."""
        if (bar := self._bar()) and self.now and total:
            share = self._share(done / total)
            bar.show(STEPS[self.now][0], share, detail, self._share((done + size) / total) - share)

    def say(self, text: str) -> None:
        """A line of text about a large table, for a listener that is a plain function."""
        if self.listener is not None and not isinstance(self.listener, Bar):
            self.listener(text)

    def finish(self) -> None:
        self._close()
        if bar := self._bar():
            bar.close()

    def _close(self) -> None:
        t = time.perf_counter()
        if self.now:
            self.seconds[self.now] = self.seconds.get(self.now, 0) + t - self._since
        self._since = t
        self.now = None

    def _share(self, within: float) -> float:
        if self.now not in self.names:
            return 0.0
        before = sum(STEPS[n][1] for n in self.names[:self.names.index(self.now)])
        return (before + STEPS[self.now][1] * min(1.0, max(0.0, within))) / self.total


class Bar:
    """One line, redrawn twice a second by a thread of its own, so the time moves on during a long query."""

    def __init__(self, stream=None, write=None):
        self.stream = stream or sys.stderr
        self.write = write  # a function that shows the line (a notebook); None: draw on the stream
        self.began = time.perf_counter()
        self.guess: float | None = None
        self.label, self.detail, self.share = "", "", 0.0
        self._share_at = 0.0  # seconds after the start at which the share last grew
        self._ahead, self._ahead_since = 0.0, 0.0  # the share of the part being worked on, and since when
        self._drawn = 0
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, daemon=True, name="relational-profiler-progress")
        self._thread.start()

    def show(self, label: str, share: float, detail: str, ahead: float = 0.0) -> None:
        with self._lock:
            now = time.perf_counter() - self.began
            self.label, self.detail = label, detail
            self._ahead, self._ahead_since = ahead, now
            if share > self.share:
                self.share, self._share_at = share, now

    def total(self) -> float | None:
        """The whole time, roughly: from what is done so far once that says something, else from the input's size."""
        if self.share >= 0.08 and self._share_at >= FIRST_LOOK:
            return self._share_at / self.share
        return self.guess

    def reached(self, elapsed: float) -> float:
        """The share that is done, with the part being worked on filling up slowly: one long query on a large table
        must not look like a stop. It never quite reaches the end of the part."""
        total = self.total() or 10.0
        usual = max(self._ahead * total, 0.5)
        return min(1.0, self.share + self._ahead * (1 - math.exp(-max(0.0, elapsed - self._ahead_since) / usual)))

    def left(self, elapsed: float) -> float | None:
        """Seconds still to go, roughly. None for a short run."""
        total = self.total()
        if total is None or max(total, elapsed) < LONG_RUN:
            return None
        return max(total - elapsed, total * (1 - self.reached(elapsed)))

    def line(self, elapsed: float) -> str:
        full = int(BAR * self.reached(elapsed))
        text = f"{self.label}{f': {self.detail}' if self.detail else ''}"
        parts = [f"[{'#' * full}{'-' * (BAR - full)}]", clock(elapsed)]
        left = self.left(elapsed)
        about = time_range(left) if left is not None else None
        if about:
            parts.append(f"{about} left")
        return f"{text}  {'  '.join(parts)}" if self.write else f"{'  '.join(parts)}  {text}"

    def _run(self) -> None:
        if self._stop.wait(QUIET_START):
            return
        while True:
            self._draw()
            if self._stop.wait(0.5):
                return

    def _draw(self) -> None:
        with self._lock:
            text = self.line(time.perf_counter() - self.began)
        try:
            if self.write:
                self.write(text)
                self._drawn = len(text)
                return
            text = text[:max(20, shutil.get_terminal_size().columns - 1)]
            self.stream.write("\r" + text + " " * max(0, self._drawn - len(text)))
            self.stream.flush()
            self._drawn = len(text)
        except (OSError, ValueError, UnicodeError):  # the terminal went away: the run matters more
            self._stop.set()

    def close(self) -> None:
        """Stop drawing and leave the line empty, so what is printed next starts on a clean one."""
        self._stop.set()
        self._thread.join(timeout=2)
        if not self._drawn:
            return
        try:
            if self.write:
                self.write("")
            else:
                self.stream.write("\r" + " " * self._drawn + "\r")
                self.stream.flush()
        except (OSError, ValueError):
            pass
        self._drawn = 0


def in_notebook() -> bool:
    """Running inside a Jupyter kernel (JupyterLab, VS Code, Colab)?"""
    shell = getattr(sys.modules.get("IPython"), "get_ipython", lambda: None)()
    return getattr(shell, "kernel", None) is not None


def make_bar(stream=None):
    """A bar for a person who is watching: in a terminal or a notebook. None in CI, or when the output goes to a
    file or another program."""
    if in_notebook():
        from IPython.display import display

        handle = display({"text/plain": ""}, raw=True, display_id=True)
        return Bar(write=lambda text: handle.update({"text/plain": text}, raw=True))
    stream = stream or sys.stderr
    if os.environ.get("CI") or os.environ.get("TERM") == "dumb" or not getattr(stream, "isatty", lambda: False)():
        return None
    return Bar(stream)
