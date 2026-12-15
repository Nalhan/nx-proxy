"""Zero-dependency HTTP client SDK for talking to the in-NX bridge server."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from nx_proxy.config import resolve_client_config


class NXProxyError(RuntimeError):
    """Base error for nx-proxy client failures."""


class NXConnectionError(NXProxyError):
    """Raised when the in-NX bridge cannot be reached."""


class NXExecutionError(NXProxyError):
    """Raised when code executed inside NX fails (when raise_on_error=True)."""

    def __init__(self, response: Dict[str, Any]) -> None:
        self.response = response
        msg = response.get("error") or "NX execution failed"
        super().__init__(msg)


class NXProxyClient:
    """Client for executing NXOpen commands against a running NX session."""

    def __init__(
        self,
        host: Optional[str] = None,
        port: Optional[int] = None,
        token: Optional[str] = None,
        timeout: Optional[float] = None,
        state_file: Optional[Path] = None,
    ) -> None:
        cfg = resolve_client_config(
            host=host,
            port=port,
            token=token,
            timeout=timeout,
            state_file=state_file,
        )
        self.host: str = cfg["host"]
        self.port: int = cfg["port"]
        self.token: Optional[str] = cfg["token"]
        self.timeout: float = cfg["timeout"]

    @property
    def base_url(self) -> str:
        return "http://{}:{}".format(self.host, self.port)

    def _request(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        query: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        url = self.base_url + path
        if query:
            filtered = {k: str(v) for k, v in query.items() if v is not None}
            if filtered:
                url += "?" + urllib.parse.urlencode(filtered)

        headers: Dict[str, str] = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token

        data: Optional[bytes] = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        eff_timeout = self.timeout if timeout is None else float(timeout)

        try:
            with urllib.request.urlopen(req, timeout=eff_timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {"ok": True}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
                if isinstance(body, dict):
                    body.setdefault("http_status", exc.code)
                    return body
            except Exception:
                pass
            return {
                "ok": False,
                "http_status": exc.code,
                "error_code": "HTTP_ERROR",
                "error": raw or str(exc),
            }
        except (urllib.error.URLError, ConnectionError, OSError) as exc:
            raise NXConnectionError(
                "Could not connect to nx-proxy bridge at {} ({}). "
                "Ensure Siemens NX is running and nx-proxy is installed "
                "(run `python -m nx_proxy install` and restart NX, or Ctrl+U `nx_plugin\\startup\\NXProxyHost.dll`).".format(
                    self.base_url, exc
                )
            ) from exc

    # ------------------------------------------------------------------
    # High-level endpoints
    # ------------------------------------------------------------------

    def health(self, timeout: float = 5.0) -> Dict[str, Any]:
        return self._request("GET", "/health", query={"timeout": timeout}, timeout=timeout + 2.0)

    def session(self, timeout: float = 15.0) -> Dict[str, Any]:
        return self._request("GET", "/session", query={"timeout": timeout}, timeout=timeout + 2.0)

    def part_info(
        self,
        name: Optional[str] = None,
        detail: str = "summary",
        max_items: int = 200,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        return self._request(
            "GET",
            "/part",
            query={"name": name, "detail": detail, "max_items": max_items, "timeout": timeout},
            timeout=timeout + 2.0,
        )

    def execute(
        self,
        code: str,
        mode: str = "exec",
        isolated: bool = False,
        undo_mark: bool = True,
        undo_label: Optional[str] = None,
        rollback_on_error: bool = False,
        lock_ui: bool = True,
        timeout: Optional[float] = None,
        raise_on_error: bool = False,
    ) -> Dict[str, Any]:
        eff_timeout = self.timeout if timeout is None else float(timeout)
        resp = self._request(
            "POST",
            "/exec",
            payload={
                "code": code,
                "mode": mode,
                "isolated": isolated,
                "undo_mark": undo_mark,
                "undo_label": undo_label,
                "rollback_on_error": rollback_on_error,
                "lock_ui": lock_ui,
                "timeout": eff_timeout,
            },
            timeout=eff_timeout + 5.0,
        )
        if raise_on_error and not resp.get("ok"):
            raise NXExecutionError(resp)
        return resp

    def eval(
        self,
        expression: str,
        isolated: bool = False,
        lock_ui: bool = True,
        timeout: Optional[float] = None,
        raise_on_error: bool = False,
    ) -> Dict[str, Any]:
        return self.execute(
            code=expression,
            mode="eval",
            isolated=isolated,
            undo_mark=False,
            lock_ui=lock_ui,
            timeout=timeout,
            raise_on_error=raise_on_error,
        )

    def run_file(
        self,
        path: str,
        call_main: bool = True,
        args: Optional[List[str]] = None,
        undo_mark: bool = True,
        undo_label: Optional[str] = None,
        rollback_on_error: bool = False,
        lock_ui: bool = True,
        timeout: Optional[float] = None,
        raise_on_error: bool = False,
    ) -> Dict[str, Any]:
        resolved = str(Path(path).expanduser().resolve())
        eff_timeout = self.timeout if timeout is None else float(timeout)
        resp = self._request(
            "POST",
            "/exec-file",
            payload={
                "path": resolved,
                "call_main": call_main,
                "args": args,
                "undo_mark": undo_mark,
                "undo_label": undo_label,
                "rollback_on_error": rollback_on_error,
                "lock_ui": lock_ui,
                "timeout": eff_timeout,
            },
            timeout=eff_timeout + 5.0,
        )
        if raise_on_error and not resp.get("ok"):
            raise NXExecutionError(resp)
        return resp

    def introspect(
        self,
        symbol: str,
        include_private: bool = False,
        max_members: int = 200,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/introspect",
            payload={
                "symbol": symbol,
                "include_private": include_private,
                "max_members": max_members,
                "timeout": timeout,
            },
            timeout=timeout + 2.0,
        )

    def screenshot(
        self,
        output_path: Optional[str] = None,
        image_format: str = "png",
        background: str = "original",
        include_base64: bool = False,
        enhance_edges: bool = False,
        timeout: float = 30.0,
    ) -> Dict[str, Any]:
        resolved = str(Path(output_path).expanduser().resolve()) if output_path else None
        return self._request(
            "POST",
            "/screenshot",
            payload={
                "output_path": resolved,
                "format": image_format,
                "background": background,
                "include_base64": include_base64,
                "enhance_edges": enhance_edges,
                "timeout": timeout,
            },
            timeout=timeout + 5.0,
        )

    def undo(self, steps: int = 1, mark_id: Any = None, timeout: float = 30.0) -> Dict[str, Any]:
        return self._request(
            "POST",
            "/undo",
            payload={"steps": steps, "mark_id": mark_id, "timeout": timeout},
            timeout=timeout + 2.0,
        )

    def reset(self, timeout: float = 15.0) -> Dict[str, Any]:
        return self._request("POST", "/reset", payload={"timeout": timeout}, timeout=timeout + 2.0)

    def shutdown(self, timeout: float = 10.0) -> Dict[str, Any]:
        return self._request("POST", "/shutdown", payload={}, timeout=timeout)
