"""Single-line console progress bar for batch operations."""
import re
import shutil
import sys
import threading
import time
import unicodedata

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _text_width(text: str) -> int:
    """Display width, counting CJK wide characters as 2 and ignoring ANSI codes."""
    width = 0
    for char in _ANSI_RE.sub("", str(text)):
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def _fit_text(text: str, max_width: int) -> str:
    if max_width <= 0:
        return ""
    width = 0
    result = []
    for char in str(text):
        char_width = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if width + char_width > max_width:
            break
        result.append(char)
        width += char_width
    return "".join(result)


class ConsoleProgress:
    """Render a single-line progress bar on a TTY; disabled otherwise.

    The total can grow while the work runs (e.g. deferred commands), so the
    bar is based on completed units rather than a fixed target count.
    """

    def __init__(self, total: int = 0, label: str = "检查", stream=None,
                 enabled: bool | None = None, prefix=None):
        self.total = max(int(total or 0), 0)
        self.label = label
        self.prefix = prefix
        self.done = 0
        self.started = time.time()
        self.stream = stream or sys.stdout
        isatty = getattr(self.stream, "isatty", None)
        tty = bool(isatty and isatty())
        self.enabled = tty if enabled is None else (tty and bool(enabled))
        self._rendered = False
        self._lock = threading.RLock()
        self._last_render = 0.0
        self._suspend_depth = 0

    def add_total(self, count: int) -> None:
        """Register more work units (e.g. deferred commands)."""
        if int(count or 0) <= 0:
            return
        with self._lock:
            self.total += int(count)
        self._render()

    def tick(self, detail: str = "") -> None:
        """Mark one work unit as completed."""
        with self._lock:
            self.done += 1
        self._render(detail)

    def advance(self, detail: str = "") -> None:
        self.tick(detail)

    def update(self, done: int | None = None, detail: str = "") -> None:
        if done is not None:
            with self._lock:
                self.done = max(0, int(done))
        self._render(detail)

    def complete(self) -> None:
        """Mark all registered units as done (e.g. commands skipped after a failure)."""
        with self._lock:
            self.done = max(self.done, self.total)

    def suspend(self) -> None:
        """Temporarily clear/hide the bar for interactive prompts or prints."""
        if not self.enabled:
            return
        with self._lock:
            self._suspend_depth += 1
            if self._suspend_depth == 1 and self._rendered:
                self.stream.write("\r\033[K")
                self.stream.flush()

    def resume(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._suspend_depth:
                self._suspend_depth -= 1
            if self._suspend_depth:
                return
            self._last_render = 0.0
        self._render()

    def close(self) -> None:
        if not self.enabled or not self._rendered:
            return
        self._render(final=True)
        with self._lock:
            self.stream.write("\n")
            self.stream.flush()

    def _prefix_text(self) -> str:
        value = self.prefix
        if callable(value):
            try:
                value = value()
            except Exception:
                value = ""
        return str(value or "")

    def _render(self, detail: str = "", final: bool = False) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._suspend_depth > 0 and not final:
                return
            now = time.time()
            if not final and now - self._last_render < 0.05:
                return
            self._last_render = now
            width = 24
            ratio = self.done / self.total if self.total else 0.0
            filled = int(width * ratio)
            bar = "#" * filled + "-" * (width - filled)
            count = f"{self.done}/{self.total}" if self.total else f"{self.done}/?"
            line = f"{self._prefix_text()}{self.label}: [{bar}] {count}"
            suffix = f" ({int(now - self.started)}s)"
            text = " ".join(str(detail or "").split())
            if text:
                columns = shutil.get_terminal_size((120, 20)).columns
                available = columns - 1 - _text_width(line) - _text_width(suffix) - 1
                text = _fit_text(text, available)
                if text:
                    line += f" {text}"
            line += suffix
            self.stream.write(f"\r{line}\033[K")
            self.stream.flush()
            self._rendered = True

    def __enter__(self):
        self.update(0)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
