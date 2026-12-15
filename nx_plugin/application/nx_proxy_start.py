"""Start the nx-proxy bridge in foreground Win32-pumping mode on NX's main thread.

Run via:
  - NX MenuBar: NX Proxy -> Start Proxy Bridge (Interactive Pump)
  - Or Alt+F8 / Ctrl+U -> select this script

Runs completely single-threaded on NX's main thread (zero background Python
threads, zero ctypes WNDPROC callbacks) while pumping Win32 messages so NX's
viewport repaints live. Stop via `python -m nx_proxy shutdown` (or by closing
the small status window if available).
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nx_proxy.bridge.server import start_bridge  # noqa: E402


def main() -> None:
    try:
        import NXOpen  # type: ignore

        session = NXOpen.Session.GetSession()
        lw = session.ListingWindow
        lw.Open()
        lw.WriteLine("[nx-proxy] Starting bridge on http://127.0.0.1:8765 (foreground_poll)...")
        lw.WriteLine("[nx-proxy] Run `python -m nx_proxy shutdown` to return control to NX.")
    except Exception:
        pass
    start_bridge(foreground=True, pump_ui=True)


def GetUnloadOption(arg):  # noqa: N802, ANN001, ANN201
    return 1  # Immediately (clean teardown already completed before main() returns)


if __name__ == "__main__":
    main()
