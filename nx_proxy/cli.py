"""CLI runner for executing NXOpen scripts and commands in a running NX session."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from nx_proxy import __version__
from nx_proxy.client import NXConnectionError, NXProxyClient


def _print_json(data: Dict[str, Any]) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _emit_exec_result(resp: Dict[str, Any], as_json: bool) -> int:
    if as_json:
        _print_json(resp)
        return 0 if resp.get("ok") else 1

    stdout = resp.get("stdout") or ""
    stderr = resp.get("stderr") or ""
    if stdout:
        sys.stdout.write(stdout)
        if not stdout.endswith("\n"):
            sys.stdout.write("\n")
    if stderr:
        sys.stderr.write(stderr)
        if not stderr.endswith("\n"):
            sys.stderr.write("\n")

    if not resp.get("ok"):
        tb = resp.get("traceback")
        if tb:
            sys.stderr.write(tb)
            if not tb.endswith("\n"):
                sys.stderr.write("\n")
        else:
            err_code = resp.get("error_code", "ERROR")
            sys.stderr.write("[{}] {}\n".format(err_code, resp.get("error", "Unknown error")))
        if resp.get("rolled_back"):
            sys.stderr.write("[nx-proxy] Rolled back NX session to undo mark.\n")
        return 1

    result = resp.get("result")
    if result is not None:
        if isinstance(result, str):
            print(result)
        else:
            print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _set_windows_user_env(name: str, value: Optional[str]) -> None:
    import ctypes
    import winreg

    key_path = "Environment"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
        if value is None:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass
        else:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)

    # Notify running shells / Explorer of environment change
    from ctypes import wintypes

    HWND_BROADCAST = 0xFFFF
    WM_SETTINGCHANGE = 0x001A
    SMTO_ABORTIFHUNG = 0x0002
    send_msg = ctypes.windll.user32.SendMessageTimeoutW
    send_msg.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        ctypes.c_size_t,
        wintypes.LPCWSTR,
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
    ]
    send_msg.restype = ctypes.c_ssize_t
    send_msg(HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG, 300, None)


def _get_windows_user_env(name: str) -> Optional[str]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, name)
            return str(val) if val else None
    except FileNotFoundError:
        return None


def _cmd_install(args: argparse.Namespace) -> int:
    if sys.platform != "win32":
        print("Automatic registry install is Windows-only. Set UGII_USER_DIR or custom_dirs.dat manually.")
        return 1

    repo_root = Path(__file__).resolve().parent.parent
    plugin_dir = str((repo_root / "nx_plugin").resolve())

    existing_user_dir = _get_windows_user_env("UGII_USER_DIR")
    existing_custom_file = _get_windows_user_env("UGII_CUSTOM_DIRECTORY_FILE")

    # Strategy:
    # 1. If UGII_CUSTOM_DIRECTORY_FILE already points to a writable user file, append plugin_dir.
    # 2. Else if UGII_USER_DIR is unset or already points to plugin_dir, set UGII_USER_DIR.
    # 3. Else (UGII_USER_DIR is used by another tool), create %LOCALAPPDATA%\nx-proxy\custom_dirs.dat
    #    including the default custom_dirs.dat plus plugin_dir, and set UGII_CUSTOM_DIRECTORY_FILE.
    action = ""
    target = ""

    if existing_custom_file and not args.use_user_dir:
        cfile = Path(os.path.expandvars(existing_custom_file))
        lines = cfile.read_text(encoding="utf-8").splitlines() if cfile.exists() else []
        if plugin_dir not in [ln.strip() for ln in lines]:
            lines.append(plugin_dir)
            cfile.parent.mkdir(parents=True, exist_ok=True)
            cfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
            action = "appended_custom_dirs_file"
        else:
            action = "already_installed"
        target = str(cfile)
    elif not existing_user_dir or existing_user_dir.lower() == plugin_dir.lower():
        _set_windows_user_env("UGII_USER_DIR", plugin_dir)
        action = "already_installed" if (existing_user_dir and existing_user_dir.lower() == plugin_dir.lower()) else "set_ugii_user_dir"
        target = "UGII_USER_DIR={}".format(plugin_dir)
    else:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        cfile = Path(base) / "nx-proxy" / "custom_dirs.dat"
        cfile.parent.mkdir(parents=True, exist_ok=True)
        content = (
            "# Managed by nx-proxy\n"
            '#include "$UGII_DEFAULT_MENU_DIR\\custom_dirs.dat"\n'
            "{}\n"
        ).format(plugin_dir)
        cfile.write_text(content, encoding="utf-8")
        _set_windows_user_env("UGII_CUSTOM_DIRECTORY_FILE", str(cfile))
        action = "created_custom_dirs_file"
        target = "UGII_CUSTOM_DIRECTORY_FILE={}".format(cfile)

    # Automatically compile (and sign if available) the non-blocking .NET host DLL
    host_build = None
    try:
        from nx_proxy.host.build import build_host_dll

        host_build = build_host_dll(sign=True)
    except Exception as exc:
        host_build = {"ok": False, "error": str(exc)}

    info = {
        "ok": True,
        "action": action,
        "target": target,
        "nx_plugin_dir": plugin_dir,
        "host_dll": host_build,
        "next_step": "Restart Siemens NX so it auto-loads NXProxyHost.dll on startup.",
    }
    if args.json:
        _print_json(info)
    else:
        print("nx-proxy installed ({}): {}".format(action, target))
        if host_build and host_build.get("ok"):
            print("Built native .NET host DLL: {} (signed={})".format(host_build["dll"], host_build["signed"]))
        elif host_build:
            print("Note: Could not build .NET host DLL ({}); foreground Python pump still works.".format(host_build.get("error")))
        print("Restart Siemens NX to auto-start the non-blocking bridge on http://127.0.0.1:8765.")
    return 0


def _cmd_build_host(args: argparse.Namespace) -> int:
    from nx_proxy.host.build import build_host_dll

    try:
        res = build_host_dll(
            ugii_base_dir=args.ugii_base_dir,
            output_path=Path(args.out) if args.out else None,
            sign=not args.no_sign,
        )
    except Exception as exc:
        if args.json:
            _print_json({"ok": False, "error": str(exc)})
        else:
            sys.stderr.write("[BUILD_ERROR] {}\n".format(exc))
        return 1

    if args.json:
        _print_json(res)
    else:
        print("Built {} (compiler={}, signed={})".format(res["dll"], res["compiler"], res["signed"]))
    return 0


def _cmd_uninstall(args: argparse.Namespace) -> int:
    if sys.platform != "win32":
        print("Automatic registry uninstall is Windows-only.")
        return 1

    repo_root = Path(__file__).resolve().parent.parent
    plugin_dir = str((repo_root / "nx_plugin").resolve())
    removed: List[str] = []

    existing_user_dir = _get_windows_user_env("UGII_USER_DIR")
    if existing_user_dir and existing_user_dir.lower() == plugin_dir.lower():
        _set_windows_user_env("UGII_USER_DIR", None)
        removed.append("UGII_USER_DIR")

    existing_custom_file = _get_windows_user_env("UGII_CUSTOM_DIRECTORY_FILE")
    if existing_custom_file:
        cfile = Path(os.path.expandvars(existing_custom_file))
        if cfile.exists():
            lines = cfile.read_text(encoding="utf-8").splitlines()
            new_lines = [ln for ln in lines if ln.strip().lower() != plugin_dir.lower()]
            if len(new_lines) != len(lines):
                if cfile.parent.name == "nx-proxy" and cfile.name == "custom_dirs.dat":
                    cfile.unlink()
                    _set_windows_user_env("UGII_CUSTOM_DIRECTORY_FILE", None)
                    removed.append("UGII_CUSTOM_DIRECTORY_FILE")
                else:
                    cfile.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
                    removed.append(str(cfile))

    info = {"ok": True, "removed": removed}
    if args.json:
        _print_json(info)
    else:
        if removed:
            print("Removed nx-proxy NX startup config:", ", ".join(removed))
        else:
            print("No nx-proxy NX startup configuration was found.")
    return 0


def _cmd_api(args: argparse.Namespace) -> int:
    from nx_proxy.cad import API_CHEATSHEET

    if args.json:
        _print_json({"ok": True, "cheatsheet": API_CHEATSHEET})
    else:
        print(API_CHEATSHEET.rstrip())
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    plugin_dir = repo_root / "nx_plugin"
    host_dll = plugin_dir / "startup" / "NXProxyHost.dll"
    fg_script = plugin_dir / "nx_proxy_foreground.py"
    ugii_base = os.environ.get("UGII_BASE_DIR", "<not set>")
    ugii_user = os.environ.get("UGII_USER_DIR", "<not set>")
    ugii_custom = os.environ.get("UGII_CUSTOM_DIRECTORY_FILE", "<not set>")

    info = {
        "repo_root": str(repo_root),
        "nx_plugin_dir": str(plugin_dir),
        "host_dll": str(host_dll),
        "host_dll_built": host_dll.is_file(),
        "foreground_script_alt_f8": str(fg_script),
        "env": {
            "UGII_BASE_DIR": ugii_base,
            "UGII_USER_DIR": ugii_user,
            "UGII_CUSTOM_DIRECTORY_FILE": ugii_custom,
        },
    }

    if args.json:
        _print_json(info)
        return 0

    print("nx-proxy {} setup guide".format(__version__))
    print("=" * 60)
    print("Detected UGII_BASE_DIR             :", ugii_base)
    print("Detected UGII_USER_DIR             :", ugii_user)
    print("Detected UGII_CUSTOM_DIRECTORY_FILE:", ugii_custom)
    print("Native host DLL built              :", "yes ({})".format(host_dll) if host_dll.is_file() else "no")
    print()
    print("Recommended — One-command install & auto-start:")
    print("  1. python -m nx_proxy install")
    print("     (compiles & signs NXProxyHost.dll and sets UGII_USER_DIR)")
    print("  2. Restart Siemens NX")
    print("  3. python -m nx_proxy status")
    print()
    print("Attach to an already-running NX session (no restart):")
    print("  1. python -m nx_proxy build-host")
    print("  2. In NX press Ctrl+U and select:")
    print("     {}".format(host_dll))
    print()
    print("Pure-Python fallback (Alt+F8 or headless run_journal.exe):")
    print("  Run: {}".format(fg_script))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nx-proxy",
        description="Execute Python NXOpen scripts and commands in a running Siemens NX session.",
    )
    parser.add_argument("--version", action="version", version="nx-proxy {}".format(__version__))
    parser.add_argument("--host", default=None, help="Bridge host (default: discovery file / NX_PROXY_HOST / 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bridge port (default: discovery file / NX_PROXY_PORT / 8765)")
    parser.add_argument("--token", default=None, help="Optional auth token (default: NX_PROXY_TOKEN)")
    parser.add_argument("--timeout", type=float, default=None, help="Command timeout in seconds (default: 60)")
    parser.add_argument("--json", action="store_true", help="Output raw JSON response")

    sub = parser.add_subparsers(dest="command", required=True)

    # run <script.py>
    p_run = sub.add_parser("run", help="Execute a Python NXOpen script file (or '-' for stdin) in NX")
    p_run.add_argument("script", help="Path to .py NXOpen script, or '-' to read from stdin")
    p_run.add_argument("script_args", nargs="*", help="Arguments passed to sys.argv inside the script")
    p_run.add_argument("--no-main", action="store_true", help="Do not auto-invoke main() if no __main__ guard exists")
    p_run.add_argument("--no-undo-mark", action="store_true", help="Do not set an NX undo mark before running")
    p_run.add_argument("--undo-label", default=None, help="Custom NX undo mark label")
    p_run.add_argument("--rollback-on-error", action="store_true", help="Undo NX changes automatically if the script raises")
    p_run.add_argument("--no-lock-ui", action="store_true", help="Do not call UI.LockAccess() during execution")

    # exec <code>
    p_exec = sub.add_parser("exec", help="Execute inline Python NXOpen code in the persistent session namespace")
    p_exec.add_argument("code", nargs="?", default="-", help="Python code string, or '-' / omit to read from stdin")
    p_exec.add_argument("--isolated", action="store_true", help="Execute in a fresh isolated namespace")
    p_exec.add_argument("--no-undo-mark", action="store_true", help="Do not set an NX undo mark")
    p_exec.add_argument("--undo-label", default=None, help="Custom NX undo mark label")
    p_exec.add_argument("--rollback-on-error", action="store_true", help="Undo NX changes automatically on error")
    p_exec.add_argument("--no-lock-ui", action="store_true", help="Do not call UI.LockAccess() during execution")

    # eval <expr>
    p_eval = sub.add_parser("eval", help="Evaluate a Python expression in the running NX session")
    p_eval.add_argument("expression", help="Python expression to evaluate")
    p_eval.add_argument("--isolated", action="store_true", help="Evaluate in a fresh isolated namespace")
    p_eval.add_argument("--no-lock-ui", action="store_true", help="Do not call UI.LockAccess()")

    # status
    sub.add_parser("status", help="Check bridge health and active NX session summary")

    # session
    sub.add_parser("session", help="Inspect open parts, active work/display part, and UI lock status")

    # part
    p_part = sub.add_parser("part", help="Inspect bodies, features, sketches, expressions, and components")
    p_part.add_argument("--name", default=None, help="Target part leaf name or full path (default: work part)")
    p_part.add_argument("--detail", choices=["summary", "full"], default="summary", help="Detail level")
    p_part.add_argument("--max-items", type=int, default=200, help="Max items per collection")

    # inspect-body
    p_ib = sub.add_parser("inspect-body", help="Inspect a body's bounding box, planar faces, and circular/vertical edges")
    p_ib.add_argument("--index", type=int, default=0, help="Solid body index (default: 0)")

    # api
    sub.add_parser("api", help="Print compact quick-reference cheat sheet for pre-bound `cad.*` helpers")

    # introspect
    p_intro = sub.add_parser("introspect", help="Inspect live NXOpen / NXOpen.UF classes, methods, and docstrings")
    p_intro.add_argument("symbol", help="Dotted symbol path, e.g. NXOpen.Features.ExtrudeBuilder")
    p_intro.add_argument("--private", action="store_true", help="Include private/dunder attributes")
    p_intro.add_argument("--max-members", type=int, default=200, help="Maximum members to return")

    # screenshot
    p_shot = sub.add_parser("screenshot", help="Export the NX graphics viewport as an image")
    p_shot.add_argument("--out", default=None, help="Output file path (default: temp directory)")
    p_shot.add_argument("--format", default="png", choices=["png", "jpg", "bmp", "gif", "tiff"])
    p_shot.add_argument("--background", default="original", choices=["original", "transparent", "custom"])
    p_shot.add_argument("--enhance-edges", action="store_true")

    # undo
    p_undo = sub.add_parser("undo", help="Undo the last nx-proxy command in NX")
    p_undo.add_argument("--steps", type=int, default=1, help="Number of undo marks to roll back")

    # reset
    sub.add_parser("reset", help="Reset the persistent Python execution namespace")

    # shutdown
    sub.add_parser("shutdown", help="Gracefully stop the in-NX bridge server")

    # setup
    sub.add_parser("setup", help="Print NX installation paths and setup instructions")

    # install / uninstall / build-host
    p_install = sub.add_parser("install", help="Configure Windows user env and build NXProxyHost.dll so NX auto-starts nx-proxy")
    p_install.add_argument("--use-user-dir", action="store_true", help="Prefer UGII_USER_DIR over existing custom_dirs.dat")
    sub.add_parser("uninstall", help="Remove nx-proxy from Windows user NX startup configuration")

    p_build = sub.add_parser("build-host", help="Compile (and optionally sign) NXProxyHost.dll for the installed NX version")
    p_build.add_argument("--ugii-base-dir", default=None, help="Override UGII_BASE_DIR")
    p_build.add_argument("--out", default=None, help="Output DLL path (default: nx_plugin/startup/NXProxyHost.dll)")
    p_build.add_argument("--no-sign", action="store_true", help="Skip SignDotNet.exe signing")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "setup":
        return _cmd_setup(args)
    if args.command == "api":
        return _cmd_api(args)
    if args.command == "install":
        return _cmd_install(args)
    if args.command == "uninstall":
        return _cmd_uninstall(args)
    if args.command == "build-host":
        return _cmd_build_host(args)

    client = NXProxyClient(
        host=args.host,
        port=args.port,
        token=args.token,
        timeout=args.timeout,
    )

    try:
        if args.command == "status":
            resp = client.health(timeout=args.timeout or 5.0)
            _print_json(resp)
            return 0 if resp.get("ok") else 1

        if args.command == "session":
            resp = client.session(timeout=args.timeout or 15.0)
            _print_json(resp)
            return 0 if resp.get("ok") else 1

        if args.command == "part":
            resp = client.part_info(
                name=args.name,
                detail=args.detail,
                max_items=args.max_items,
                timeout=args.timeout or 30.0,
            )
            _print_json(resp)
            return 0 if resp.get("ok") else 1

        if args.command == "inspect-body":
            resp = client.eval(
                expression="cad.describe_body(cad.body({}))".format(int(args.index)),
                timeout=args.timeout or 30.0,
            )
            if args.json:
                _print_json(resp)
            elif resp.get("ok"):
                _print_json(resp.get("result"))
            else:
                return _emit_exec_result(resp, as_json=False)
            return 0 if resp.get("ok") else 1

        if args.command == "run":
            if args.script == "-":
                code = sys.stdin.read()
                resp = client.execute(
                    code=code,
                    mode="exec",
                    isolated=True,
                    undo_mark=not args.no_undo_mark,
                    undo_label=args.undo_label or "nx-proxy stdin",
                    rollback_on_error=args.rollback_on_error,
                    lock_ui=not args.no_lock_ui,
                    timeout=args.timeout,
                )
            else:
                resp = client.run_file(
                    path=args.script,
                    call_main=not args.no_main,
                    args=args.script_args or None,
                    undo_mark=not args.no_undo_mark,
                    undo_label=args.undo_label,
                    rollback_on_error=args.rollback_on_error,
                    lock_ui=not args.no_lock_ui,
                    timeout=args.timeout,
                )
            return _emit_exec_result(resp, as_json=args.json)

        if args.command == "exec":
            code = sys.stdin.read() if args.code == "-" else args.code
            resp = client.execute(
                code=code,
                mode="exec",
                isolated=args.isolated,
                undo_mark=not args.no_undo_mark,
                undo_label=args.undo_label,
                rollback_on_error=args.rollback_on_error,
                lock_ui=not args.no_lock_ui,
                timeout=args.timeout,
            )
            return _emit_exec_result(resp, as_json=args.json)

        if args.command == "eval":
            resp = client.eval(
                expression=args.expression,
                isolated=args.isolated,
                lock_ui=not args.no_lock_ui,
                timeout=args.timeout,
            )
            return _emit_exec_result(resp, as_json=args.json)

        if args.command == "introspect":
            resp = client.introspect(
                symbol=args.symbol,
                include_private=args.private,
                max_members=args.max_members,
                timeout=args.timeout or 15.0,
            )
            _print_json(resp)
            return 0 if resp.get("ok") else 1

        if args.command == "screenshot":
            resp = client.screenshot(
                output_path=args.out,
                image_format=args.format,
                background=args.background,
                enhance_edges=args.enhance_edges,
                timeout=args.timeout or 30.0,
            )
            _print_json(resp)
            return 0 if resp.get("ok") else 1

        if args.command == "undo":
            resp = client.undo(steps=args.steps, timeout=args.timeout or 30.0)
            _print_json(resp)
            return 0 if resp.get("ok") else 1

        if args.command == "reset":
            resp = client.reset(timeout=args.timeout or 15.0)
            _print_json(resp)
            return 0 if resp.get("ok") else 1

        if args.command == "shutdown":
            resp = client.shutdown(timeout=args.timeout or 10.0)
            _print_json(resp)
            return 0 if resp.get("ok") else 1

    except NXConnectionError as exc:
        if args.json:
            _print_json({"ok": False, "error_code": "CONNECTION_ERROR", "error": str(exc)})
        else:
            sys.stderr.write("[CONNECTION_ERROR] {}\n".format(exc))
        return 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
