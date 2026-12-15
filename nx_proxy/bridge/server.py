"""HTTP JSON bridge server running inside a Siemens NX session.

Supports two zero-thread main-thread polling modes designed specifically for
Siemens NX's embedded CPython runtime (where NX holds the Python GIL on the
main thread when idle in its C++ GUI loop):

- `win32_timer` (default for interactive NX startup / Ctrl+U): creates an
  invisible Win32 HWND_MESSAGE window with a 20ms WM_TIMER on NX's main UI
  thread. Each tick runs a non-blocking `select()` on the listening socket and
  handles incoming HTTP requests directly on NX's main thread. Zero background
  Python threads are spawned, so there is no GIL starvation and no
  `Py_EndInterpreter: not the last thread` issue.
- `foreground_poll` (default for Alt+F8 Journal Play and headless
  `run_journal.exe`): runs a single-threaded `select()` + Win32 message-pump
  loop on NX's main thread until `/shutdown` is called.
- `threaded` (optional, used when an explicit BaseDispatcher is passed in
  unit tests): runs a ThreadingHTTPServer on a background thread and submits
  work to the provided dispatcher.
"""

from __future__ import annotations

import hmac
import json
import os
import select
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Dict, Optional
from urllib.parse import parse_qs, urlparse

from nx_proxy.bridge.dispatcher import (
    BaseDispatcher,
    DispatchTimeoutError,
    DispatcherStoppedError,
    Win32TimerPoller,
    pump_win32_messages,
)
from nx_proxy.bridge.executor import NXExecutor
from nx_proxy.config import remove_session_state, resolve_bind_config, write_session_state

MAX_BODY_BYTES = 16 * 1024 * 1024  # 16 MiB
CLIENT_SOCKET_TIMEOUT = 5.0


class _SingleThreadHTTPServer(HTTPServer):
    allow_reuse_address = True


class _ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class NXBridgeServer:
    """Manages the HTTP server, main-thread execution strategy, executor, and discovery state."""

    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        token: Optional[str] = None,
        mode: Optional[str] = None,
        dispatcher: Optional[BaseDispatcher] = None,
        executor: Optional[NXExecutor] = None,
        state_file: Optional[Path] = None,
        write_state: bool = True,
        poll_interval_ms: int = 20,
    ) -> None:
        cfg = resolve_bind_config(host=host, port=port, token=token)
        self.host: str = cfg["host"]
        self.port: int = cfg["port"]
        self.token: Optional[str] = cfg["token"]
        self.executor: NXExecutor = executor or NXExecutor()
        self.dispatcher: Optional[BaseDispatcher] = dispatcher
        self._state_file: Optional[Path] = state_file
        self._write_state: bool = write_state
        self._poll_interval_ms: int = poll_interval_ms

        if mode is not None:
            self._mode = mode
        elif dispatcher is not None:
            self._mode = "threaded"
        elif os.name == "nt" and not self.executor._is_batch():
            self._mode = "win32_timer"
        else:
            self._mode = "foreground_poll"

        self._httpd: Optional[HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self._timer_poller: Optional[Win32TimerPoller] = None
        self._started = False
        self._stop_requested = False
        self._stop_lock = threading.Lock()

    @property
    def dispatch_mode(self) -> str:
        if self._mode == "threaded" and self.dispatcher is not None:
            return self.dispatcher.mode
        return self._mode

    @property
    def queue_depth(self) -> int:
        if self.dispatcher is not None:
            return self.dispatcher.queue_depth
        return 0

    @property
    def is_running(self) -> bool:
        return self._started and self._httpd is not None

    def _log_nx(self, message: str) -> None:
        try:
            session = self.executor.get_session()
            if session is not None and hasattr(session, "LogFile"):
                session.LogFile.WriteLine("[nx-proxy] " + message)
        except Exception:
            pass

    def _make_handler_class(self):
        bridge = self

        class RequestHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self) -> None:
                super().setup()
                try:
                    self.request.settimeout(CLIENT_SOCKET_TIMEOUT)
                except Exception:
                    pass

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()

            def _check_auth(self) -> bool:
                expected = bridge.token
                if not expected:
                    return True
                header = self.headers.get("Authorization", "")
                supplied = ""
                if header.startswith("Bearer "):
                    supplied = header[7:].strip()
                elif self.headers.get("X-NX-Proxy-Token"):
                    supplied = self.headers.get("X-NX-Proxy-Token", "").strip()
                if not supplied or not hmac.compare_digest(supplied, expected):
                    self._send_json(
                        401,
                        {
                            "ok": False,
                            "error_code": "UNAUTHORIZED",
                            "error": "Missing or invalid NX_PROXY_TOKEN.",
                        },
                    )
                    return False
                return True

            def _read_json_body(self) -> Optional[Dict[str, Any]]:
                raw_len = self.headers.get("Content-Length")
                if not raw_len:
                    return {}
                try:
                    length = int(raw_len)
                except ValueError:
                    self._send_json(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "Invalid Content-Length."})
                    return None
                if length < 0 or length > MAX_BODY_BYTES:
                    self._send_json(413, {"ok": False, "error_code": "PAYLOAD_TOO_LARGE", "error": "Request body too large."})
                    return None
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    data = json.loads(raw.decode("utf-8"))
                except Exception as exc:
                    self._send_json(400, {"ok": False, "error_code": "INVALID_JSON", "error": str(exc)})
                    return None
                if not isinstance(data, dict):
                    self._send_json(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "JSON body must be an object."})
                    return None
                return data

            def _dispatch(self, fn: Callable[[], Dict[str, Any]], timeout: float = 60.0) -> None:
                try:
                    if bridge._mode == "threaded" and bridge.dispatcher is not None:
                        res = bridge.dispatcher.submit(fn, timeout=timeout)
                    else:
                        # Already executing directly on NX's main thread!
                        res = fn()
                    self._send_json(200, res)
                except DispatchTimeoutError as exc:
                    self._send_json(
                        504,
                        {
                            "ok": False,
                            "error_code": "DISPATCH_TIMEOUT",
                            "error": str(exc),
                        },
                    )
                except DispatcherStoppedError as exc:
                    self._send_json(
                        503,
                        {
                            "ok": False,
                            "error_code": "BRIDGE_STOPPED",
                            "error": str(exc),
                        },
                    )
                except ValueError as exc:
                    self._send_json(
                        400,
                        {
                            "ok": False,
                            "error_code": "BAD_REQUEST",
                            "error": str(exc),
                        },
                    )
                except LookupError as exc:
                    self._send_json(
                        404,
                        {
                            "ok": False,
                            "error_code": "NOT_FOUND",
                            "error": str(exc),
                        },
                    )
                except Exception as exc:
                    self._send_json(
                        500,
                        {
                            "ok": False,
                            "error_code": "INTERNAL_ERROR",
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                        },
                    )

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                query = parse_qs(parsed.query)

                if not self._check_auth():
                    return

                if path == "/health":
                    timeout = float(query.get("timeout", ["5"])[0])
                    self._dispatch(
                        lambda: bridge.executor.health_info(
                            host=bridge.host,
                            port=bridge.port,
                            mode=bridge.dispatch_mode,
                            queue_depth=bridge.queue_depth,
                        ),
                        timeout=timeout,
                    )
                    return

                if path == "/session":
                    timeout = float(query.get("timeout", ["15"])[0])
                    self._dispatch(bridge.executor.session_info, timeout=timeout)
                    return

                if path == "/part":
                    part_name = query.get("name", [None])[0]
                    detail = query.get("detail", ["summary"])[0]
                    max_items = int(query.get("max_items", ["200"])[0])
                    timeout = float(query.get("timeout", ["30"])[0])
                    self._dispatch(
                        lambda: bridge.executor.part_info(
                            part_name=part_name,
                            detail=detail,
                            max_items=max_items,
                        ),
                        timeout=timeout,
                    )
                    return

                self._send_json(404, {"ok": False, "error_code": "NOT_FOUND", "error": "Unknown route: " + path})

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_auth():
                    return

                parsed = urlparse(self.path)
                path = parsed.path.rstrip("/") or "/"
                body = self._read_json_body()
                if body is None:
                    return

                timeout = float(body.get("timeout", 60.0))

                if path == "/exec":
                    code = body.get("code")
                    if not isinstance(code, str):
                        self._send_json(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "Missing string field 'code'."})
                        return
                    self._dispatch(
                        lambda: bridge.executor.execute(
                            code=code,
                            mode=str(body.get("mode", "exec")),
                            isolated=bool(body.get("isolated", False)),
                            undo_mark=bool(body.get("undo_mark", True)),
                            undo_label=body.get("undo_label"),
                            rollback_on_error=bool(body.get("rollback_on_error", False)),
                            lock_ui=bool(body.get("lock_ui", True)),
                        ),
                        timeout=timeout,
                    )
                    return

                if path == "/exec-file":
                    file_path = body.get("path")
                    if not isinstance(file_path, str) or not file_path.strip():
                        self._send_json(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "Missing string field 'path'."})
                        return
                    args = body.get("args")
                    if args is not None and not isinstance(args, list):
                        self._send_json(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "'args' must be a list of strings."})
                        return
                    self._dispatch(
                        lambda: bridge.executor.execute_file(
                            path=file_path,
                            call_main=bool(body.get("call_main", True)),
                            args=[str(a) for a in args] if args is not None else None,
                            undo_mark=bool(body.get("undo_mark", True)),
                            undo_label=body.get("undo_label"),
                            rollback_on_error=bool(body.get("rollback_on_error", False)),
                            lock_ui=bool(body.get("lock_ui", True)),
                        ),
                        timeout=timeout,
                    )
                    return

                if path == "/introspect":
                    symbol = body.get("symbol")
                    if not isinstance(symbol, str) or not symbol.strip():
                        self._send_json(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "Missing string field 'symbol'."})
                        return
                    self._dispatch(
                        lambda: bridge.executor.introspect(
                            symbol=symbol.strip(),
                            include_private=bool(body.get("include_private", False)),
                            max_members=int(body.get("max_members", 200)),
                        ),
                        timeout=timeout,
                    )
                    return

                if path == "/screenshot":
                    self._dispatch(
                        lambda: bridge.executor.screenshot(
                            output_path=body.get("output_path"),
                            image_format=str(body.get("format", "png")),
                            background=str(body.get("background", "original")),
                            include_base64=bool(body.get("include_base64", False)),
                            enhance_edges=bool(body.get("enhance_edges", False)),
                        ),
                        timeout=timeout,
                    )
                    return

                if path == "/undo":
                    self._dispatch(
                        lambda: bridge.executor.undo(
                            steps=int(body.get("steps", 1)),
                            mark_id=body.get("mark_id"),
                        ),
                        timeout=timeout,
                    )
                    return

                if path == "/reset":
                    self._dispatch(bridge.executor.reset_namespace, timeout=timeout)
                    return

                if path == "/shutdown":
                    bridge._stop_requested = True
                    self._send_json(200, {"ok": True, "message": "NX proxy bridge shutting down."})
                    if bridge._mode == "threaded":
                        threading.Thread(target=bridge.stop, daemon=True, name="nx-proxy-shutdown").start()
                    return

                self._send_json(404, {"ok": False, "error_code": "NOT_FOUND", "error": "Unknown route: " + path})

        return RequestHandler

    def poll_once(self, timeout: float = 0.0, max_requests: int = 4) -> int:
        """Poll the HTTP socket once on the main thread and handle ready requests."""
        httpd = self._httpd
        if httpd is None or not self._started:
            return 0
        handled = 0
        wait = timeout
        while handled < max_requests and self._started and not self._stop_requested:
            try:
                readable, _, _ = select.select([httpd.fileno()], [], [], wait)
            except (OSError, ValueError):
                break
            if not readable:
                break
            httpd._handle_request_noblock()
            handled += 1
            wait = 0.0

        if self._stop_requested:
            self.stop()
        return handled

    def start(self) -> Dict[str, Any]:
        """Bind the HTTP socket and activate the configured serving mode."""
        if self._started:
            return self.connection_info()

        self._stop_requested = False
        handler_cls = self._make_handler_class()

        if self._mode == "threaded":
            self._httpd = _ThreadingHTTPServer((self.host, self.port), handler_cls)
            self.host, self.port = self._httpd.server_address[0], self._httpd.server_address[1]
            self._thread = threading.Thread(
                target=self._httpd.serve_forever,
                kwargs={"poll_interval": 0.2},
                daemon=True,
                name="nx-proxy-http",
            )
            self._thread.start()
        elif self._mode == "win32_timer":
            self._httpd = _SingleThreadHTTPServer((self.host, self.port), handler_cls)
            self.host, self.port = self._httpd.server_address[0], self._httpd.server_address[1]
            self._timer_poller = Win32TimerPoller(
                poll_fn=lambda: self.poll_once(timeout=0.0, max_requests=4),
                interval_ms=self._poll_interval_ms,
            )
        elif self._mode == "foreground_poll":
            self._httpd = _SingleThreadHTTPServer((self.host, self.port), handler_cls)
            self.host, self.port = self._httpd.server_address[0], self._httpd.server_address[1]
        else:
            raise ValueError("Unsupported bridge mode: {}".format(self._mode))

        self._started = True
        info = self.connection_info()
        if self._write_state:
            try:
                write_session_state(info, state_file=self._state_file)
            except Exception:
                pass
        self._log_nx("Bridge listening on http://{}:{} (mode={})".format(self.host, self.port, self.dispatch_mode))
        return info

    def serve_foreground(self, pump_ui: Optional[bool] = None) -> None:
        """Run the blocking single-threaded poll loop on NX's main thread."""
        if not self._started:
            self.start()
        should_pump = (not self.executor._is_batch()) if pump_ui is None else pump_ui
        should_pump = should_pump and (os.name == "nt")
        try:
            while self._started and not self._stop_requested:
                if should_pump:
                    pump_win32_messages()
                self.poll_once(timeout=0.02, max_requests=8)
        finally:
            self.stop()

    def connection_info(self) -> Dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "pid": os.getpid(),
            "dispatch_mode": self.dispatch_mode,
            "token_required": bool(self.token),
            "nx_version": self.executor._nx_version(),
            "is_batch": self.executor._is_batch(),
            "started_at": time.time(),
        }

    def stop(self) -> None:
        """Stop serving, release sockets/timers/windows, and clean up discovery state."""
        with self._stop_lock:
            if not self._started:
                return
            self._started = False
            self._stop_requested = True
            httpd = self._httpd
            self._httpd = None
            server_thread = self._thread
            self._thread = None
            poller = self._timer_poller
            self._timer_poller = None

        self._log_nx("Bridge stopping on http://{}:{}".format(self.host, self.port))

        if poller is not None:
            try:
                poller.stop()
            except Exception:
                pass

        if httpd is not None:
            if server_thread is not None:
                try:
                    httpd.shutdown()
                except Exception:
                    pass
            try:
                httpd.server_close()
            except Exception:
                pass

        if server_thread is not None and server_thread is not threading.current_thread():
            server_thread.join(timeout=5.0)

        if self.dispatcher is not None:
            self.dispatcher.stop()

        if self._write_state:
            remove_session_state(state_file=self._state_file, expected_pid=os.getpid())


# ---------------------------------------------------------------------------
# Process-wide singleton helpers (used by NX startup/launcher scripts)
# ---------------------------------------------------------------------------

_GLOBAL_LOCK = threading.Lock()
_GLOBAL_BRIDGE: Optional[NXBridgeServer] = None


def get_active_bridge() -> Optional[NXBridgeServer]:
    with _GLOBAL_LOCK:
        if _GLOBAL_BRIDGE is not None and _GLOBAL_BRIDGE.is_running:
            return _GLOBAL_BRIDGE
        return None


def start_bridge(
    host: Optional[str] = None,
    port: Optional[int] = None,
    token: Optional[str] = None,
    foreground: bool = False,
    pump_ui: Optional[bool] = None,
) -> Dict[str, Any]:
    """Start the process-global NX bridge server (idempotent if already running)."""
    global _GLOBAL_BRIDGE
    with _GLOBAL_LOCK:
        if _GLOBAL_BRIDGE is not None and _GLOBAL_BRIDGE.is_running:
            return _GLOBAL_BRIDGE.connection_info()

        is_batch = NXExecutor()._is_batch()
        mode = "foreground_poll" if (foreground or is_batch) else "win32_timer"
        executor = NXExecutor(owns_main_loop=(mode == "foreground_poll"))

        bridge = NXBridgeServer(
            host=host,
            port=port,
            token=token,
            mode=mode,
            executor=executor,
        )
        info = bridge.start()
        _GLOBAL_BRIDGE = bridge

    if mode == "foreground_poll":
        try:
            bridge.serve_foreground(pump_ui=pump_ui)
        finally:
            stop_bridge()
    return info


def stop_bridge() -> bool:
    """Stop the process-global NX bridge server if running."""
    global _GLOBAL_BRIDGE
    with _GLOBAL_LOCK:
        bridge = _GLOBAL_BRIDGE
        _GLOBAL_BRIDGE = None
    if bridge is None:
        return False
    bridge.stop()
    return True
