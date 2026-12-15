"""Foreground pump launcher for Alt+F8 (Play Journal) or headless run_journal.exe.

Runs the HTTP server on a background thread while the main thread pumps Win32
messages (in GUI mode) or blocks on the job queue (in batch mode) until
`nx-proxy shutdown` is called.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from nx_proxy.bridge.server import start_bridge  # noqa: E402


def main() -> None:
    start_bridge(foreground=True)


if __name__ == "__main__":
    main()
