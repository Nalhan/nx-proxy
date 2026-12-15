"""Show nx-proxy bridge status inside Siemens NX."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nx_proxy.bridge.server import get_active_bridge  # noqa: E402
from nx_proxy.config import read_session_state  # noqa: E402


def main() -> None:
    bridge = get_active_bridge()
    state = read_session_state()
    if bridge is not None:
        info = bridge.connection_info()
        msg = "nx-proxy bridge is RUNNING on http://{host}:{port} (pid={pid}, mode={dispatch_mode})".format(**info)
    elif state and state.get("pid") == os.getpid():
        msg = "nx-proxy host is RUNNING on http://{host}:{port} (pid={pid}, mode={dispatch_mode})".format(**state)
    else:
        msg = "nx-proxy bridge is NOT running in this NX session (pid={}).".format(os.getpid())
    try:
        import NXOpen  # type: ignore

        session = NXOpen.Session.GetSession()
        lw = session.ListingWindow
        lw.Open()
        lw.WriteLine(msg)
    except Exception:
        print(msg)


def GetUnloadOption(arg):  # noqa: N802, ANN001, ANN201
    return 1  # Immediately


if __name__ == "__main__":
    main()
