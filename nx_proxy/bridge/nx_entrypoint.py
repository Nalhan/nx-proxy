"""Single-call Python entrypoint invoked by NXProxyHost.dll via Session.Execute().

Because Siemens NX enters this function directly on NX's main UI thread with
the Python GIL properly managed by NX itself, there are:
  - zero background Python threads inside ugraf.exe
  - zero ctypes WNDPROC callbacks
  - zero "Work in Progress" blocking dialogs (NX stays 100% interactive!)
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Optional

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nx_proxy.bridge.executor import NXExecutor  # noqa: E402

_EXECUTOR: Optional[NXExecutor] = None


def _get_executor() -> NXExecutor:
    global _EXECUTOR
    if _EXECUTOR is None:
        _EXECUTOR = NXExecutor()
    return _EXECUTOR


def _response(status: int, payload: Dict[str, Any]) -> str:
    return json.dumps({"status": status, "body": payload}, ensure_ascii=False)


def handle_http_request(request_json: str) -> str:
    """Process one HTTP request envelope from NXProxyHost.dll on NX's main thread."""
    try:
        envelope = json.loads(request_json)
    except Exception as exc:
        return _response(400, {"ok": False, "error_code": "INVALID_ENVELOPE", "error": str(exc)})

    method = str(envelope.get("method", "GET")).upper()
    path = str(envelope.get("path", "/")).rstrip("/") or "/"
    query: Dict[str, str] = envelope.get("query") or {}
    body_raw = envelope.get("body_raw") or ""
    host = str(envelope.get("host", "127.0.0.1"))
    port = int(envelope.get("port", 8765))
    dispatch_mode = str(envelope.get("dispatch_mode", "dotnet_winforms_invoke"))

    body: Dict[str, Any] = {}
    if method == "POST" and body_raw:
        try:
            parsed_body = json.loads(body_raw)
        except Exception as exc:
            return _response(400, {"ok": False, "error_code": "INVALID_JSON", "error": str(exc)})
        if not isinstance(parsed_body, dict):
            return _response(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "JSON body must be an object."})
        body = parsed_body

    executor = _get_executor()

    try:
        if method == "GET":
            if path == "/health":
                return _response(
                    200,
                    executor.health_info(host=host, port=port, mode=dispatch_mode, queue_depth=0),
                )
            if path == "/session":
                return _response(200, executor.session_info())
            if path == "/part":
                return _response(
                    200,
                    executor.part_info(
                        part_name=query.get("name") or None,
                        detail=query.get("detail") or "summary",
                        max_items=int(query.get("max_items") or "200"),
                    ),
                )
            return _response(404, {"ok": False, "error_code": "NOT_FOUND", "error": "Unknown route: " + path})

        if method == "POST":
            if path == "/exec":
                code = body.get("code")
                if not isinstance(code, str):
                    return _response(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "Missing string field 'code'."})
                return _response(
                    200,
                    executor.execute(
                        code=code,
                        mode=str(body.get("mode", "exec")),
                        isolated=bool(body.get("isolated", False)),
                        undo_mark=bool(body.get("undo_mark", True)),
                        undo_label=body.get("undo_label"),
                        rollback_on_error=bool(body.get("rollback_on_error", False)),
                        lock_ui=bool(body.get("lock_ui", True)),
                    ),
                )

            if path == "/exec-file":
                file_path = body.get("path")
                if not isinstance(file_path, str) or not file_path.strip():
                    return _response(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "Missing string field 'path'."})
                args = body.get("args")
                if args is not None and not isinstance(args, list):
                    return _response(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "'args' must be a list."})
                return _response(
                    200,
                    executor.execute_file(
                        path=file_path,
                        call_main=bool(body.get("call_main", True)),
                        args=[str(a) for a in args] if args is not None else None,
                        undo_mark=bool(body.get("undo_mark", True)),
                        undo_label=body.get("undo_label"),
                        rollback_on_error=bool(body.get("rollback_on_error", False)),
                        lock_ui=bool(body.get("lock_ui", True)),
                    ),
                )

            if path == "/introspect":
                symbol = body.get("symbol")
                if not isinstance(symbol, str) or not symbol.strip():
                    return _response(400, {"ok": False, "error_code": "BAD_REQUEST", "error": "Missing string field 'symbol'."})
                return _response(
                    200,
                    executor.introspect(
                        symbol=symbol.strip(),
                        include_private=bool(body.get("include_private", False)),
                        max_members=int(body.get("max_members", 200)),
                    ),
                )

            if path == "/screenshot":
                return _response(
                    200,
                    executor.screenshot(
                        output_path=body.get("output_path"),
                        image_format=str(body.get("format", "png")),
                        background=str(body.get("background", "original")),
                        include_base64=bool(body.get("include_base64", False)),
                        enhance_edges=bool(body.get("enhance_edges", False)),
                    ),
                )

            if path == "/undo":
                return _response(
                    200,
                    executor.undo(
                        steps=int(body.get("steps", 1)),
                        mark_id=body.get("mark_id"),
                    ),
                )

            if path == "/reset":
                return _response(200, executor.reset_namespace())

            return _response(404, {"ok": False, "error_code": "NOT_FOUND", "error": "Unknown route: " + path})

        return _response(405, {"ok": False, "error_code": "METHOD_NOT_ALLOWED", "error": "Unsupported method: " + method})
    except ValueError as exc:
        return _response(400, {"ok": False, "error_code": "BAD_REQUEST", "error": str(exc)})
    except LookupError as exc:
        return _response(404, {"ok": False, "error_code": "NOT_FOUND", "error": str(exc)})
    except Exception as exc:
        return _response(
            500,
            {
                "ok": False,
                "error_code": "INTERNAL_ERROR",
                "error_type": type(exc).__name__,
                "error": str(exc),
            },
        )
