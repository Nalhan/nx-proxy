"""Shared configuration and session discovery helpers (Python 3.8+ stdlib only)."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional

from nx_proxy import DEFAULT_HOST, DEFAULT_PORT

ENV_HOST = "NX_PROXY_HOST"
ENV_PORT = "NX_PROXY_PORT"
ENV_TOKEN = "NX_PROXY_TOKEN"
ENV_STATE_FILE = "NX_PROXY_STATE_FILE"
ENV_TIMEOUT = "NX_PROXY_TIMEOUT"
ENV_AUTO_START = "NX_PROXY_AUTO_START"


def default_state_file() -> Path:
    """Return the default path used to advertise the running NX bridge session."""
    override = os.environ.get(ENV_STATE_FILE)
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return Path(base) / "nx-proxy" / "session.json"


def resolve_bind_config(
    host: Optional[str] = None,
    port: Optional[int] = None,
    token: Optional[str] = None,
) -> Dict[str, Any]:
    """Resolve bind host, port, and optional auth token from args + environment."""
    resolved_host = host or os.environ.get(ENV_HOST) or DEFAULT_HOST
    if port is not None:
        resolved_port = int(port)
    else:
        env_port = os.environ.get(ENV_PORT)
        resolved_port = int(env_port) if env_port else DEFAULT_PORT
    resolved_token = token if token is not None else os.environ.get(ENV_TOKEN)
    if resolved_token == "":
        resolved_token = None
    return {
        "host": resolved_host,
        "port": resolved_port,
        "token": resolved_token,
    }


def write_session_state(info: Dict[str, Any], state_file: Optional[Path] = None) -> Path:
    """Atomically write session discovery metadata to disk."""
    path = state_file or default_state_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    payload = json.dumps(info, indent=2)
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(str(tmp_path), str(path))
    return path


def remove_session_state(state_file: Optional[Path] = None, expected_pid: Optional[int] = None) -> None:
    """Remove the discovery file if present (and owned by expected_pid when given)."""
    path = state_file or default_state_file()
    if not path.exists():
        return
    if expected_pid is not None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("pid") != expected_pid:
                return
        except Exception:
            pass
    try:
        path.unlink()
    except OSError:
        pass


def read_session_state(state_file: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    """Read session discovery metadata if available."""
    path = state_file or default_state_file()
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def resolve_client_config(
    host: Optional[str] = None,
    port: Optional[int] = None,
    token: Optional[str] = None,
    timeout: Optional[float] = None,
    state_file: Optional[Path] = None,
) -> Dict[str, Any]:
    """Resolve client connection settings using explicit args -> env -> discovery file -> defaults."""
    state = read_session_state(state_file) or {}

    resolved_host = host or os.environ.get(ENV_HOST) or state.get("host") or DEFAULT_HOST
    if port is not None:
        resolved_port = int(port)
    elif os.environ.get(ENV_PORT):
        resolved_port = int(os.environ[ENV_PORT])
    elif state.get("port"):
        resolved_port = int(state["port"])
    else:
        resolved_port = DEFAULT_PORT

    resolved_token = token if token is not None else os.environ.get(ENV_TOKEN)
    if resolved_token == "":
        resolved_token = None

    if timeout is not None:
        resolved_timeout = float(timeout)
    elif os.environ.get(ENV_TIMEOUT):
        resolved_timeout = float(os.environ[ENV_TIMEOUT])
    else:
        resolved_timeout = 60.0

    return {
        "host": resolved_host,
        "port": resolved_port,
        "token": resolved_token,
        "timeout": resolved_timeout,
    }
