"""Employee-facing Pause / Resume / Stop / Quit System Tray controller for ``pb_runner``.

Uses ``pystray`` + ``Pillow`` on Windows workstations when available and degrades
gracefully to a thread-safe headless/CLI interactive controller on Linux or in
environments without GUI/tray dependencies.

Statuses shown clearly to the workstation user:
- ``Connected`` (green): online and accepting scoped workflow tasks
- ``Paused`` (amber): connected/idle, refusing new tasks until resumed
- ``Busy`` (blue): executing an active task (can be aborted via Stop Current Task)
- ``Disconnected`` (red/gray): offline or reconnecting to Project-Brain Server
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from typing import Any, Callable, TextIO

logger = logging.getLogger(__name__)

STATUS_CONNECTED = "Connected"
STATUS_PAUSED = "Paused"
STATUS_BUSY = "Busy"
STATUS_DISCONNECTED = "Disconnected"

VALID_STATUSES: frozenset[str] = frozenset(
    {
        STATUS_CONNECTED,
        STATUS_PAUSED,
        STATUS_BUSY,
        STATUS_DISCONNECTED,
    }
)

_STATUS_COLORS: dict[str, tuple[int, int, int, int]] = {
    STATUS_CONNECTED: (34, 197, 94, 255),      # emerald green
    STATUS_PAUSED: (245, 158, 11, 255),        # amber
    STATUS_BUSY: (59, 130, 246, 255),          # blue
    STATUS_DISCONNECTED: (239, 68, 68, 255),   # red
}

try:
    import pystray  # type: ignore[import-not-found]
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]

    _HAS_PYSTRAY = True
except ImportError:  # pragma: no cover - expected in headless Linux CI
    pystray = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    _HAS_PYSTRAY = False


def _render_status_icon(status: str) -> Any:
    """Create a 64x64 circular status badge icon using Pillow."""
    if not _HAS_PYSTRAY or Image is None or ImageDraw is None:
        return None
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    fill = _STATUS_COLORS.get(status, _STATUS_COLORS[STATUS_DISCONNECTED])
    # Outer white ring for visibility on light & dark Windows taskbars
    draw.ellipse((4, 4, 60, 60), fill=(255, 255, 255, 255))
    draw.ellipse((9, 9, 55, 55), fill=fill)
    if status == STATUS_PAUSED:
        # Crisp white pause bars
        draw.rectangle((22, 20, 28, 44), fill=(255, 255, 255, 255))
        draw.rectangle((36, 20, 42, 44), fill=(255, 255, 255, 255))
    elif status == STATUS_BUSY:
        # Inner activity dot
        draw.ellipse((24, 24, 40, 40), fill=(255, 255, 255, 255))
    return img


def _can_use_gui_tray(headless_override: bool | None) -> bool:
    if headless_override is True:
        return False
    if not _HAS_PYSTRAY:
        return False
    if headless_override is False:
        return True
    # Default to GUI tray on Windows (or macOS/Linux when a display server is present).
    if os.name == "nt":
        return True
    if sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


class RunnerTrayController:
    """Employee workstation controller for Pause / Resume / Stop Current Task / Quit."""

    def __init__(
        self,
        *,
        client_name: str = "Project-Brain Runner",
        on_pause_change: Callable[[bool], Any] | None = None,
        on_stop_current_task: Callable[[], Any] | None = None,
        on_quit: Callable[[], Any] | None = None,
        headless: bool | None = None,
        initial_status: str = STATUS_DISCONNECTED,
    ) -> None:
        self.client_name = client_name.strip() or "Project-Brain Runner"
        self._on_pause_change = on_pause_change
        self._on_stop_current_task = on_stop_current_task
        self._on_quit = on_quit

        self._lock = threading.RLock()
        self._status: str = (
            initial_status if initial_status in VALID_STATUSES else STATUS_DISCONNECTED
        )
        self._pre_pause_status: str = STATUS_CONNECTED
        self._paused: bool = self._status == STATUS_PAUSED
        self._current_task_id: str | None = None
        self._running: bool = False
        self._quit_requested = threading.Event()

        self._use_gui: bool = _can_use_gui_tray(headless)
        self._icon: Any = None
        self._thread: threading.Thread | None = None

    @property
    def is_gui_mode(self) -> bool:
        """True when running with a live ``pystray`` desktop tray icon."""
        return self._use_gui

    @property
    def status(self) -> str:
        with self._lock:
            return self._status

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    @property
    def current_task_id(self) -> str | None:
        with self._lock:
            return self._current_task_id

    @property
    def quit_requested(self) -> bool:
        return self._quit_requested.is_set()

    def get_state(self) -> dict[str, Any]:
        """Return a snapshot of current runner UI state."""
        with self._lock:
            return {
                "client_name": self.client_name,
                "status": self._status,
                "paused": self._paused,
                "current_task_id": self._current_task_id,
                "gui_mode": self._use_gui,
                "running": self._running,
                "quit_requested": self._quit_requested.is_set(),
            }

    def _format_tooltip(self) -> str:
        with self._lock:
            if self._status == STATUS_BUSY and self._current_task_id:
                return f"{self.client_name} - {self._status} ({self._current_task_id})"
            return f"{self.client_name} - {self._status}"

    def _refresh_gui_icon(self) -> None:
        icon = self._icon
        if icon is None:
            return
        try:
            current_status = self.status
            icon.title = self._format_tooltip()
            rendered = _render_status_icon(current_status)
            if rendered is not None:
                icon.icon = rendered
            icon.update_menu()
        except Exception as exc:  # pragma: no cover - GUI driver specific
            logger.debug("Tray icon refresh skipped: %s", exc)

    def _safe_callback(self, fn: Callable[..., Any] | None, *args: Any) -> None:
        if fn is None:
            return
        try:
            fn(*args)
        except Exception as exc:
            logger.warning("RunnerTrayController callback error: %s", exc)

    def set_status(self, status: str, *, task_id: str | None = None) -> None:
        """Update displayed status (``Connected`` / ``Paused`` / ``Busy`` / ``Disconnected``)."""
        if status not in VALID_STATUSES:
            raise ValueError(
                f"Invalid tray status {status!r}; expected one of {sorted(VALID_STATUSES)}"
            )
        with self._lock:
            self._status = status
            if status == STATUS_PAUSED:
                self._paused = True
            elif status == STATUS_CONNECTED:
                self._paused = False
                self._pre_pause_status = STATUS_CONNECTED
            elif status == STATUS_DISCONNECTED:
                self._pre_pause_status = STATUS_DISCONNECTED
            if status == STATUS_BUSY:
                self._current_task_id = task_id
            else:
                self._current_task_id = None
        self._refresh_gui_icon()

    def pause(self) -> None:
        """Pause accepting new workflow tasks from Project-Brain Server."""
        changed = False
        with self._lock:
            if not self._paused:
                if self._status in (STATUS_CONNECTED, STATUS_DISCONNECTED):
                    self._pre_pause_status = self._status
                self._paused = True
                if self._status != STATUS_BUSY:
                    self._status = STATUS_PAUSED
                changed = True
        self._refresh_gui_icon()
        if changed:
            self._safe_callback(self._on_pause_change, True)

    def resume(self) -> None:
        """Resume accepting scoped workflow tasks."""
        changed = False
        with self._lock:
            if self._paused:
                self._paused = False
                if self._status == STATUS_PAUSED:
                    self._status = self._pre_pause_status
                changed = True
        self._refresh_gui_icon()
        if changed:
            self._safe_callback(self._on_pause_change, False)

    def toggle_pause(self) -> bool:
        """Toggle pause state and return the new ``paused`` boolean."""
        with self._lock:
            currently_paused = self._paused
        if currently_paused:
            self.resume()
            return False
        self.pause()
        return True

    def stop_current_task(self) -> None:
        """Abort the currently executing task immediately (local employee kill switch)."""
        self._safe_callback(self._on_stop_current_task)
        with self._lock:
            if self._status == STATUS_BUSY:
                self._current_task_id = None
                self._status = STATUS_PAUSED if self._paused else STATUS_CONNECTED
        self._refresh_gui_icon()

    def quit(self) -> None:
        """Request clean shutdown of the runner and stop the tray icon."""
        if self._quit_requested.is_set():
            return
        self._quit_requested.set()
        self._safe_callback(self._on_quit)
        self.stop()

    def _build_pystray_menu(self) -> Any:
        if not _HAS_PYSTRAY or pystray is None:
            return None

        def _status_label(_item: Any) -> str:
            return f"Status: {self.status}"

        def _pause_label(_item: Any) -> str:
            return "Resume Runner" if self.paused else "Pause Runner"

        def _on_toggle(_icon: Any, _item: Any) -> None:
            self.toggle_pause()

        def _on_stop_task(_icon: Any, _item: Any) -> None:
            self.stop_current_task()

        def _on_quit(_icon: Any, _item: Any) -> None:
            self.quit()

        return pystray.Menu(
            pystray.MenuItem(_status_label, lambda _i, _m: None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(_pause_label, _on_toggle, checked=lambda _item: self.paused),
            pystray.MenuItem(
                "Stop Current Task",
                _on_stop_task,
                enabled=lambda _item: self.status == STATUS_BUSY,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", _on_quit),
        )

    def start(self, *, background: bool = True) -> None:
        """Start the tray icon (GUI mode) or mark headless controller active."""
        with self._lock:
            if self._running:
                return
            self._running = True

        if not self._use_gui or pystray is None:
            logger.info(
                "RunnerTrayController started in headless/CLI mode (status=%s).",
                self.status,
            )
            return

        icon = pystray.Icon(
            name="pb_runner",
            icon=_render_status_icon(self.status),
            title=self._format_tooltip(),
            menu=self._build_pystray_menu(),
        )
        self._icon = icon

        if background:
            self._thread = threading.Thread(
                target=icon.run,
                name="pb-runner-tray",
                daemon=True,
            )
            self._thread.start()
        else:  # pragma: no cover - blocking desktop mainloop
            icon.run()

    def stop(self) -> None:
        """Stop the tray icon cleanly."""
        with self._lock:
            self._running = False
            icon = self._icon
            self._icon = None

        if icon is not None:
            try:
                icon.stop()
            except Exception as exc:  # pragma: no cover
                logger.debug("Tray icon stop warning: %s", exc)

    def handle_cli_command(self, raw_command: str) -> str:
        """Process a single headless/CLI control command (``p``, ``s``, ``t``, ``q``)."""
        cmd = raw_command.strip().lower()
        if cmd in ("p", "pause", "resume", "toggle"):
            now_paused = self.toggle_pause()
            return f"Runner is now {'Paused' if now_paused else 'Resumed'} (status={self.status})."
        if cmd in ("s", "stop", "abort"):
            self.stop_current_task()
            return f"Stop signal sent to current task (status={self.status})."
        if cmd in ("t", "status", ""):
            return f"{self._format_tooltip()} | paused={self.paused}"
        if cmd in ("q", "quit", "exit"):
            self.quit()
            return "Quitting runner..."
        return "Commands: [p]ause/resume, [s]top current task, [t] status, [q]uit"

    def run_cli_loop(
        self,
        *,
        input_stream: TextIO | None = None,
        output_stream: TextIO | None = None,
    ) -> None:
        """Interactive stdin/stdout fallback loop for headless/Linux environments."""
        inp = input_stream or sys.stdin
        out = output_stream or sys.stdout
        out.write(
            f"{self.client_name} CLI control ready "
            "(commands: [p]ause/resume, [s]top task, [t] status, [q]uit)\n"
        )
        out.flush()
        while not self._quit_requested.is_set():
            line = inp.readline()
            if not line:
                break
            response = self.handle_cli_command(line)
            out.write(response + "\n")
            out.flush()


__all__ = [
    "RunnerTrayController",
    "STATUS_BUSY",
    "STATUS_CONNECTED",
    "STATUS_DISCONNECTED",
    "STATUS_PAUSED",
    "VALID_STATUSES",
]
