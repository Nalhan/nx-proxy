"""NX startup script for nx-proxy.

Kept intentionally minimal so Siemens NX startup is never delayed or blocked
(avoiding UI.GetUI() or Win32/ctypes callbacks before NX finishes initializing
its main window and sub-interpreter).

The companion `nx_proxy.men` file adds the 'NX Proxy' menu to the NX menubar
so you can start/stop the bridge once NX has loaded.
"""

from __future__ import annotations


def startup(argc, args):  # noqa: ANN001, ANN201
    try:
        import NXOpen  # type: ignore

        NXOpen.Session.GetSession().LogFile.WriteLine(
            "[nx-proxy] Startup plugin loaded. Use 'NX Proxy -> Start Proxy Bridge' to activate."
        )
    except Exception:
        pass
    return 0


def main():  # noqa: ANN201
    return startup(0, [])


def GetUnloadOption(arg):  # noqa: N802, ANN001, ANN201
    return 1  # Immediately


if __name__ == "__main__":
    main()
