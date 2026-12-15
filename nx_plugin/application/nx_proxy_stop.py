"""Stop the running nx-proxy bridge inside Siemens NX."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nx_proxy.bridge.server import stop_bridge  # noqa: E402
from nx_proxy.client import NXProxyClient  # noqa: E402
from nx_proxy.config import read_session_state  # noqa: E402


def main() -> None:
    stopped = stop_bridge()
    if not stopped:
        state = read_session_state()
        if state and state.get("pid") == os.getpid():
            try:
                client = NXProxyClient(host=state.get("host"), port=state.get("port"), timeout=3.0)
                resp = client.shutdown(timeout=3.0)
                stopped = bool(resp.get("ok"))
            except Exception:
                pass
    msg = "nx-proxy bridge stopped." if stopped else "nx-proxy bridge was not running."
    try:
        import NXOpen  # type: ignore

        session = NXOpen.Session.GetSession()
        session.LogFile.WriteLine("[nx-proxy] " + msg)
        lw = session.ListingWindow
        lw.Open()
        lw.WriteLine(msg)
    except Exception:
        print(msg)


def GetUnloadOption(arg):  # noqa: N802, ANN001, ANN201
    return 1  # Immediately


if __name__ == "__main__":
    main()
