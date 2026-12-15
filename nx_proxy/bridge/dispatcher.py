"""Main-thread dispatchers for executing NXOpen calls safely on NX's UI thread.

Siemens NX requires NXOpen API calls to run on the main thread (ugraf.exe's UI
thread). HTTP requests arrive on background worker threads and are marshaled
onto NX's main thread through one of three dispatchers:

- Win32MessageDispatcher: creates an invisible HWND_MESSAGE window on NX's main
  thread. Background threads enqueue jobs and call PostMessageW; NX's existing
  Win32 message loop dispatches our WNDPROC directly on the main thread while
  keeping NX 100% interactive.
- ForegroundPumpDispatcher: owns the main thread loop (used for Alt+F8 Journal
  Play or headless run_journal.exe batch sessions). In GUI mode it pumps Win32
  messages so NX remains responsive; in batch mode it blocks on the queue.
- DirectDispatcher: executes immediately on the calling thread (for tests).
"""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time
import uuid
from typing import Any, Callable, Optional, Tuple

WM_APP = 0x8000
WM_APP_EXEC = WM_APP + 101
WM_APP_QUIT = WM_APP + 102
WM_TIMER = 0x0113
PM_REMOVE = 0x0001
TIMER_ID_DRAIN = 1
TIMER_INTERVAL_MS = 100


class DispatchTimeoutError(TimeoutError):
    """Raised when a job does not complete within the requested timeout."""


class DispatcherStoppedError(RuntimeError):
    """Raised when submitting work to a stopped dispatcher."""


class _Job:
    __slots__ = ("fn", "event", "result", "exception", "cancelled", "enqueued_at")

    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn = fn
        self.event = threading.Event()
        self.result: Any = None
        self.exception: Optional[BaseException] = None
        self.cancelled = False
        self.enqueued_at = time.monotonic()

    def run(self) -> None:
        if self.cancelled:
            self.event.set()
            return
        try:
            self.result = self.fn()
        except BaseException as exc:  # noqa: BLE001
            self.exception = exc
        finally:
            self.event.set()


class BaseDispatcher:
    """Common interface for main-thread execution dispatchers."""

    mode: str = "base"

    def __init__(self) -> None:
        self._queue: "queue.Queue[_Job]" = queue.Queue()
        self._stopped = threading.Event()
        self._main_thread_id: int = threading.get_ident()
        self._executing = False
        self._pending_count = 0
        self._lock = threading.Lock()

    @property
    def main_thread_id(self) -> int:
        return self._main_thread_id

    @property
    def is_running(self) -> bool:
        return not self._stopped.is_set()

    @property
    def queue_depth(self) -> int:
        with self._lock:
            return self._pending_count

    def submit(self, fn: Callable[[], Any], timeout: Optional[float] = 60.0) -> Any:
        """Schedule `fn` to run on the main thread and return its result."""
        if self._stopped.is_set():
            raise DispatcherStoppedError("Dispatcher has been stopped.")

        # If already on the main thread, run directly to avoid self-deadlock.
        if threading.get_ident() == self._main_thread_id and not self._executing:
            self._executing = True
            try:
                return fn()
            finally:
                self._executing = False

        job = _Job(fn)
        with self._lock:
            if self._stopped.is_set():
                raise DispatcherStoppedError("Dispatcher has been stopped.")
            self._pending_count += 1
            self._queue.put(job)

        self._notify_main_thread()

        completed = job.event.wait(timeout=timeout)
        if not completed:
            job.cancelled = True
            raise DispatchTimeoutError(
                "Timed out after {:.1f}s waiting for NX main thread to execute command.".format(
                    timeout if timeout is not None else 0.0
                )
            )
        if job.exception is not None:
            raise job.exception
        return job.result

    def _notify_main_thread(self) -> None:
        """Wake the main thread after enqueuing a job."""

    def drain_once(self) -> int:
        """Drain all queued jobs on the main thread. Returns number processed."""
        if self._executing:
            return 0
        processed = 0
        self._executing = True
        try:
            while True:
                try:
                    job = self._queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    job.run()
                finally:
                    with self._lock:
                        self._pending_count = max(0, self._pending_count - 1)
                    processed += 1
        finally:
            self._executing = False
        return processed

    def _fail_pending_jobs(self, exc: BaseException) -> None:
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                break
            job.exception = exc
            job.event.set()
            with self._lock:
                self._pending_count = max(0, self._pending_count - 1)

    def stop(self) -> None:
        self._stopped.set()
        self._fail_pending_jobs(DispatcherStoppedError("Dispatcher stopped before job ran."))


class DirectDispatcher(BaseDispatcher):
    """Runs submitted callables synchronously on the caller's thread (testing)."""

    mode = "direct"

    def submit(self, fn: Callable[[], Any], timeout: Optional[float] = 60.0) -> Any:
        if self._stopped.is_set():
            raise DispatcherStoppedError("Dispatcher has been stopped.")
        return fn()


# ---------------------------------------------------------------------------
# Win32 bindings (strictly 64-bit safe)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    from ctypes import wintypes

    LRESULT = ctypes.c_ssize_t
    WPARAM = ctypes.c_size_t
    LPARAM = ctypes.c_ssize_t
    WNDPROCTYPE = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)
    HWND_MESSAGE = wintypes.HWND(-3)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROCTYPE),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    _user32.RegisterClassExW.restype = wintypes.ATOM

    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.UnregisterClassW.restype = wintypes.BOOL

    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    _user32.CreateWindowExW.restype = wintypes.HWND

    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.DestroyWindow.restype = wintypes.BOOL

    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    _user32.DefWindowProcW.restype = LRESULT

    _user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
    _user32.PostMessageW.restype = wintypes.BOOL

    _user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    _user32.SetTimer.restype = ctypes.c_size_t

    _user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    _user32.KillTimer.restype = wintypes.BOOL

    _user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.UINT,
    ]
    _user32.PeekMessageW.restype = wintypes.BOOL

    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.TranslateMessage.restype = wintypes.BOOL

    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.restype = LRESULT


def pump_win32_messages(max_messages: int = 64) -> int:
    """Pump pending Win32 messages on the current thread (Windows only)."""
    if sys.platform != "win32":
        return 0
    msg = wintypes.MSG()
    count = 0
    while count < max_messages and _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
        _user32.TranslateMessage(ctypes.byref(msg))
        _user32.DispatchMessageW(ctypes.byref(msg))
        count += 1
    return count


class Win32MessageDispatcher(BaseDispatcher):
    """Non-blocking dispatcher using a Win32 HWND_MESSAGE window on NX's main thread.

    Must be instantiated on NX's main UI thread (e.g. inside `startup()` or
    `main()` invoked via Ctrl+U). Keeps NX's GUI completely responsive while
    marshaling background HTTP requests onto the main thread.
    """

    mode = "win32_message"

    def __init__(self, use_fallback_timer: bool = True) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32MessageDispatcher is only supported on Windows.")
        super().__init__()
        self._hwnd: Optional[int] = None
        self._hinstance = _kernel32.GetModuleHandleW(None)
        self._class_name = "NXProxyMsgWindow_{}".format(uuid.uuid4().hex[:12])
        self._wndproc = WNDPROCTYPE(self._on_message)
        self._timer_active = False

        wndclass = WNDCLASSEXW()
        wndclass.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wndclass.style = 0
        wndclass.lpfnWndProc = self._wndproc
        wndclass.cbClsExtra = 0
        wndclass.cbWndExtra = 0
        wndclass.hInstance = self._hinstance
        wndclass.hIcon = None
        wndclass.hCursor = None
        wndclass.hbrBackground = None
        wndclass.lpszMenuName = None
        wndclass.lpszClassName = self._class_name
        wndclass.hIconSm = None

        atom = _user32.RegisterClassExW(ctypes.byref(wndclass))
        if not atom:
            err = ctypes.get_last_error()
            raise OSError(err, "RegisterClassExW failed with error {}".format(err))

        hwnd = _user32.CreateWindowExW(
            0,
            self._class_name,
            "NXProxyDispatcher",
            0,
            0,
            0,
            0,
            0,
            HWND_MESSAGE,
            None,
            self._hinstance,
            None,
        )
        if not hwnd:
            err = ctypes.get_last_error()
            _user32.UnregisterClassW(self._class_name, self._hinstance)
            raise OSError(err, "CreateWindowExW(HWND_MESSAGE) failed with error {}".format(err))

        self._hwnd = hwnd
        if use_fallback_timer:
            timer_ok = _user32.SetTimer(self._hwnd, TIMER_ID_DRAIN, TIMER_INTERVAL_MS, None)
            self._timer_active = bool(timer_ok)

    @property
    def hwnd(self) -> Optional[int]:
        return self._hwnd

    def _on_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_APP_EXEC or (msg == WM_TIMER and wparam == TIMER_ID_DRAIN):
            self.drain_once()
            return 0
        if msg == WM_APP_QUIT:
            self._destroy_window_on_main_thread()
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _notify_main_thread(self) -> None:
        hwnd = self._hwnd
        if hwnd:
            _user32.PostMessageW(hwnd, WM_APP_EXEC, 0, 0)

    def _destroy_window_on_main_thread(self) -> None:
        hwnd = self._hwnd
        self._hwnd = None
        if hwnd:
            if self._timer_active:
                _user32.KillTimer(hwnd, TIMER_ID_DRAIN)
                self._timer_active = False
            _user32.DestroyWindow(hwnd)
        if self._class_name:
            _user32.UnregisterClassW(self._class_name, self._hinstance)

    def stop(self) -> None:
        super().stop()
        hwnd = self._hwnd
        if not hwnd:
            return
        if threading.get_ident() == self._main_thread_id:
            self._destroy_window_on_main_thread()
        else:
            _user32.PostMessageW(hwnd, WM_APP_QUIT, 0, 0)


class ForegroundPumpDispatcher(BaseDispatcher):
    """Blocking main-thread dispatcher for Alt+F8 journal or run_journal.exe sessions.

    Call `serve_forever()` on NX's main thread after starting the HTTP server on
    a background thread. In interactive sessions (`pump_ui=True`), Win32
    messages are pumped between polls so NX's window stays responsive.
    """

    mode = "foreground_pump"

    def __init__(self, pump_ui: bool = True, poll_interval: float = 0.015) -> None:
        super().__init__()
        self._pump_ui = pump_ui and (sys.platform == "win32")
        self._poll_interval = poll_interval
        self._wakeup = threading.Event()

    def _notify_main_thread(self) -> None:
        self._wakeup.set()

    def serve_forever(self) -> None:
        """Run on the main thread until `stop()` is called."""
        self._main_thread_id = threading.get_ident()
        try:
            while not self._stopped.is_set():
                if self._pump_ui:
                    pump_win32_messages()
                self.drain_once()
                self._wakeup.wait(timeout=self._poll_interval)
                self._wakeup.clear()
        finally:
            self.drain_once()
            self._fail_pending_jobs(DispatcherStoppedError("Foreground loop exited."))

    def stop(self) -> None:
        super().stop()
        self._wakeup.set()


class Win32TimerPoller:
    """Single-threaded Win32 HWND_MESSAGE + WM_TIMER poller on NX's main thread.

    Avoids spawning any Python background threads inside Siemens NX (whose
    embedded CPython runtime keeps the GIL held on the main thread when idle in
    C++). Because WM_TIMER is dispatched directly on NX's main UI thread,
    PyGILState_Ensure() is reentrant and every poll callback executes safely on
    the main thread while keeping NX 100% interactive.
    """

    mode = "win32_timer"

    def __init__(self, poll_fn: Callable[[], None], interval_ms: int = 20) -> None:
        if sys.platform != "win32":
            raise RuntimeError("Win32TimerPoller is only supported on Windows.")
        self._poll_fn = poll_fn
        self._interval_ms = max(5, int(interval_ms))
        self._main_thread_id = threading.get_ident()
        self._win32_thread_id = _kernel32.GetCurrentThreadId() if hasattr(_kernel32, "GetCurrentThreadId") else 0
        self._hwnd: Optional[int] = None
        self._hinstance = _kernel32.GetModuleHandleW(None)
        self._class_name = "NXProxyTimerWin_{}".format(uuid.uuid4().hex[:12])
        self._wndproc = WNDPROCTYPE(self._on_message)
        self._timer_active = False
        self._in_poll = False
        self._stopped = False
        self.tick_count = 0
        self.last_tick_at = 0.0

        wndclass = WNDCLASSEXW()
        wndclass.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wndclass.style = 0
        wndclass.lpfnWndProc = self._wndproc
        wndclass.cbClsExtra = 0
        wndclass.cbWndExtra = 0
        wndclass.hInstance = self._hinstance
        wndclass.hIcon = None
        wndclass.hCursor = None
        wndclass.hbrBackground = None
        wndclass.lpszMenuName = None
        wndclass.lpszClassName = self._class_name
        wndclass.hIconSm = None

        atom = _user32.RegisterClassExW(ctypes.byref(wndclass))
        if not atom:
            err = ctypes.get_last_error()
            raise OSError(err, "RegisterClassExW failed with error {}".format(err))

        hwnd = _user32.CreateWindowExW(
            0,
            self._class_name,
            "NXProxyTimerPoller",
            0,
            0,
            0,
            0,
            0,
            HWND_MESSAGE,
            None,
            self._hinstance,
            None,
        )
        if not hwnd:
            err = ctypes.get_last_error()
            _user32.UnregisterClassW(self._class_name, self._hinstance)
            raise OSError(err, "CreateWindowExW(HWND_MESSAGE) failed with error {}".format(err))

        self._hwnd = hwnd
        timer_ok = _user32.SetTimer(self._hwnd, TIMER_ID_DRAIN, self._interval_ms, None)
        if not timer_ok:
            err = ctypes.get_last_error()
            _user32.DestroyWindow(self._hwnd)
            _user32.UnregisterClassW(self._class_name, self._hinstance)
            self._hwnd = None
            raise OSError(err, "SetTimer failed with error {}".format(err))
        self._timer_active = True

    @property
    def hwnd(self) -> Optional[int]:
        return self._hwnd

    @property
    def queue_depth(self) -> int:
        return 0

    def _on_message(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_TIMER and wparam == TIMER_ID_DRAIN:
            if not self._stopped and not self._in_poll:
                self._in_poll = True
                self.tick_count += 1
                self.last_tick_at = time.time()
                try:
                    self._poll_fn()
                except Exception:
                    pass
                finally:
                    self._in_poll = False
            return 0
        if msg == WM_APP_QUIT:
            self._destroy_on_main_thread()
            return 0
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _destroy_on_main_thread(self) -> None:
        hwnd = self._hwnd
        self._hwnd = None
        if hwnd:
            if self._timer_active:
                _user32.KillTimer(hwnd, TIMER_ID_DRAIN)
                self._timer_active = False
            _user32.DestroyWindow(hwnd)
        if self._class_name:
            _user32.UnregisterClassW(self._class_name, self._hinstance)

    def stop(self) -> None:
        self._stopped = True
        hwnd = self._hwnd
        if not hwnd:
            return
        if threading.get_ident() == self._main_thread_id:
            self._destroy_on_main_thread()
        else:
            _user32.PostMessageW(hwnd, WM_APP_QUIT, 0, 0)
