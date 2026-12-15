"""In-NX Python/NXOpen execution engine with undo marks, UI locking, and introspection."""

from __future__ import annotations

import ast
import base64
import contextlib
import importlib
import inspect
import io
import json
import math
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from nx_proxy import __version__
from nx_proxy import cad as _cad_module
from nx_proxy.bridge.serializer import serialize_value


class NXBusyError(RuntimeError):
    """Raised when NX UI is currently locked by an active command or modal dialog."""


class NXUnavailableError(RuntimeError):
    """Raised when NXOpen is not loaded in the current Python runtime."""


def _safe_getattr(obj: Any, attr: str, default: Any = None) -> Any:
    try:
        return getattr(obj, attr)
    except Exception:
        return default


def _try_import_nxopen() -> Tuple[Any, Any]:
    try:
        import NXOpen  # type: ignore
    except ImportError:
        return None, None
    try:
        import NXOpen.UF  # type: ignore

        nx_uf = NXOpen.UF
    except Exception:
        nx_uf = None
    return NXOpen, nx_uf


class NXExecutor:
    """Executes Python NXOpen code and structured inspection queries on NX's main thread."""

    def __init__(
        self,
        nxopen_module: Any = None,
        nxopen_uf_module: Any = None,
        session_override: Any = None,
        uf_session_override: Any = None,
        ui_override: Any = None,
        owns_main_loop: bool = False,
    ) -> None:
        if nxopen_module is None and session_override is None:
            nxopen_module, nxopen_uf_module = _try_import_nxopen()

        self._nxopen = nxopen_module
        self._nxopen_uf = nxopen_uf_module
        self._session_override = session_override
        self._uf_session_override = uf_session_override
        self._ui_override = ui_override
        self._owns_main_loop = owns_main_loop

        self._started_at = time.time()
        self._exec_count = 0
        self._undo_marks: List[Dict[str, Any]] = []
        self._namespace: Dict[str, Any] = {}
        # Do NOT call NXOpen.UI.GetUI() eagerly in __init__ (unsafe during NX startup).
        self._init_namespace(bind_nx=False)

    # ------------------------------------------------------------------
    # Live NX handle accessors
    # ------------------------------------------------------------------

    def get_session(self) -> Any:
        if self._session_override is not None:
            return self._session_override
        if self._nxopen is None:
            return None
        return self._nxopen.Session.GetSession()

    def get_uf_session(self) -> Any:
        if self._uf_session_override is not None:
            return self._uf_session_override
        if self._nxopen_uf is None:
            return None
        try:
            return self._nxopen_uf.UFSession.GetUFSession()
        except Exception:
            return None

    def get_ui(self) -> Any:
        if self._ui_override is not None:
            return self._ui_override
        session = self.get_session()
        if session is None or self._nxopen is None:
            return None
        if _safe_getattr(session, "IsBatch", False):
            return None
        try:
            return self._nxopen.UI.GetUI()
        except Exception:
            return None

    def _is_batch(self) -> bool:
        session = self.get_session()
        if session is None:
            return True
        return bool(_safe_getattr(session, "IsBatch", False))

    def _nx_version(self) -> Optional[str]:
        session = self.get_session()
        if session is None:
            return None
        for env_key in ("NX_FULL_VERSION", "UGII_VERSION"):
            try:
                val = session.GetEnvironmentVariableValue(env_key)
                if val:
                    return str(val)
            except Exception:
                continue
        return os.environ.get("UGII_BASE_DIR")

    # ------------------------------------------------------------------
    # Namespace management
    # ------------------------------------------------------------------

    def _init_namespace(self, bind_nx: bool = True) -> None:
        self._namespace = {
            "__name__": "__nx_proxy__",
            "__builtins__": __builtins__,
            "math": math,
            "json": json,
            "os": os,
            "sys": sys,
        }
        if self._nxopen is not None:
            self._namespace["NXOpen"] = self._nxopen
        if self._nxopen_uf is not None:
            self._namespace["UF"] = self._nxopen_uf
        if bind_nx:
            self._refresh_nx_bindings(self._namespace)

    def _refresh_nx_bindings(self, ns: Dict[str, Any]) -> None:
        session = self.get_session()
        uf_session = self.get_uf_session()
        ui = self.get_ui()
        work_part = None
        display_part = None
        if session is not None:
            parts = _safe_getattr(session, "Parts")
            if parts is not None:
                work_part = _safe_getattr(parts, "Work")
                display_part = _safe_getattr(parts, "Display")

        if self._nxopen is not None:
            ns["NXOpen"] = self._nxopen
        if self._nxopen_uf is not None:
            ns["UF"] = self._nxopen_uf
        ns["cad"] = _cad_module
        ns["theSession"] = session
        ns["session"] = session
        ns["theUfSession"] = uf_session
        ns["uf_session"] = uf_session
        ns["theUI"] = ui
        ns["ui"] = ui
        ns["workPart"] = work_part
        ns["work_part"] = work_part
        ns["displayPart"] = display_part
        ns["display_part"] = display_part

    def reset_namespace(self) -> Dict[str, Any]:
        self._init_namespace()
        return {"ok": True, "message": "Execution namespace reset."}

    # ------------------------------------------------------------------
    # UI Lock & Undo Mark helpers
    # ------------------------------------------------------------------

    @contextlib.contextmanager
    def _ui_lock_guard(self, lock_ui: bool):
        if not lock_ui or self._is_batch() or self._owns_main_loop:
            yield False
            return

        ui = self.get_ui()
        if ui is None:
            yield False
            return

        acquired = False
        try:
            lock_status = _safe_getattr(ui, "AskLockStatus")
            status_enum = _safe_getattr(ui, "Status")
            if callable(lock_status) and status_enum is not None:
                locked_val = _safe_getattr(status_enum, "Lock")
                current = lock_status()
                if locked_val is not None and current == locked_val:
                    raise NXBusyError(
                        "NX UI is currently locked by an active command or dialog. "
                        "Finish or cancel the active NX dialog and retry."
                    )
            if hasattr(ui, "LockAccess"):
                try:
                    ui.LockAccess()
                    acquired = True
                except Exception as exc:
                    raise NXBusyError("Could not lock NX UI access: {}".format(exc)) from exc
            yield acquired
        finally:
            if acquired and hasattr(ui, "UnlockAccess"):
                try:
                    ui.UnlockAccess()
                except Exception:
                    pass

    def _set_undo_mark(self, label: str) -> Optional[Any]:
        session = self.get_session()
        if session is None or self._nxopen is None:
            return None
        try:
            visibility = self._nxopen.Session.MarkVisibility.Visible
            mark_id = session.SetUndoMark(visibility, label)
            self._undo_marks.append(
                {
                    "mark_id": mark_id,
                    "label": label,
                    "created_at": time.time(),
                }
            )
            # Keep stack bounded
            if len(self._undo_marks) > 100:
                self._undo_marks = self._undo_marks[-100:]
            return mark_id
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    def execute(
        self,
        code: str,
        mode: str = "exec",
        isolated: bool = False,
        undo_mark: bool = True,
        undo_label: Optional[str] = None,
        rollback_on_error: bool = False,
        lock_ui: bool = True,
    ) -> Dict[str, Any]:
        """Execute Python NXOpen code on NX's main thread and return structured results."""
        if not isinstance(code, str):
            raise ValueError("`code` must be a string.")
        if mode not in ("exec", "eval"):
            raise ValueError("`mode` must be 'exec' or 'eval'.")

        start_t = time.monotonic()
        self._exec_count += 1
        label = undo_label or "nx-proxy #{}".format(self._exec_count)

        if isolated:
            ns: Dict[str, Any] = {
                "__name__": "__nx_proxy__",
                "__builtins__": __builtins__,
                "math": math,
                "json": json,
                "os": os,
                "sys": sys,
            }
            self._refresh_nx_bindings(ns)
        else:
            ns = self._namespace
            self._refresh_nx_bindings(ns)

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        sentinel = object()
        prev_result = ns.get("result", sentinel)

        mark_id = None
        rolled_back = False

        try:
            with self._ui_lock_guard(lock_ui):
                if undo_mark:
                    mark_id = self._set_undo_mark(label)

                with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                    value = self._run_code(code, mode, ns)

                if value is sentinel:
                    new_result = ns.get("result", sentinel)
                    if new_result is not sentinel and new_result is not prev_result:
                        value = new_result
                    else:
                        value = None

                elapsed_ms = round((time.monotonic() - start_t) * 1000.0, 2)
                return {
                    "ok": True,
                    "result": serialize_value(value),
                    "stdout": stdout_buf.getvalue(),
                    "stderr": stderr_buf.getvalue(),
                    "undo_mark": serialize_value(mark_id) if mark_id is not None else None,
                    "undo_label": label if mark_id is not None else None,
                    "duration_ms": elapsed_ms,
                }
        except NXBusyError as exc:
            elapsed_ms = round((time.monotonic() - start_t) * 1000.0, 2)
            return {
                "ok": False,
                "error_code": "NX_UI_BUSY",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": "",
                "stdout": stdout_buf.getvalue(),
                "stderr": stderr_buf.getvalue(),
                "rolled_back": False,
                "duration_ms": elapsed_ms,
            }
        except BaseException as exc:  # noqa: BLE001
            if rollback_on_error and mark_id is not None:
                session = self.get_session()
                if session is not None:
                    try:
                        session.UndoToMark(mark_id, label)
                        rolled_back = True
                    except Exception:
                        rolled_back = False

            elapsed_ms = round((time.monotonic() - start_t) * 1000.0, 2)
            return {
                "ok": False,
                "error_code": "EXECUTION_ERROR",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "stdout": stdout_buf.getvalue(),
                "stderr": stderr_buf.getvalue(),
                "undo_mark": serialize_value(mark_id) if mark_id is not None else None,
                "rolled_back": rolled_back,
                "duration_ms": elapsed_ms,
            }

    @staticmethod
    def _run_code(code: str, mode: str, ns: Dict[str, Any]) -> Any:
        sentinel = object()
        if mode == "eval":
            compiled = compile(code, "<nx-proxy>", "eval")
            return eval(compiled, ns, ns)  # noqa: S307

        tree = ast.parse(code, "<nx-proxy>", "exec")
        if not tree.body:
            return sentinel

        # If the final statement is an expression (like a REPL), evaluate and return it.
        if isinstance(tree.body[-1], ast.Expr):
            last_expr = ast.Expression(body=tree.body[-1].value)
            ast.fix_missing_locations(last_expr)
            prefix = ast.Module(body=tree.body[:-1], type_ignores=[])
            ast.fix_missing_locations(prefix)
            if prefix.body:
                exec(compile(prefix, "<nx-proxy>", "exec"), ns, ns)  # noqa: S102
            return eval(compile(last_expr, "<nx-proxy>", "eval"), ns, ns)  # noqa: S307

        exec(compile(tree, "<nx-proxy>", "exec"), ns, ns)  # noqa: S102
        return sentinel

    def execute_file(
        self,
        path: str,
        call_main: bool = True,
        args: Optional[List[str]] = None,
        undo_mark: bool = True,
        undo_label: Optional[str] = None,
        rollback_on_error: bool = False,
        lock_ui: bool = True,
    ) -> Dict[str, Any]:
        """Execute a Python journal/script file inside the live NX session."""
        script_path = Path(path).expanduser().resolve()
        if not script_path.is_file():
            return {
                "ok": False,
                "error_code": "FILE_NOT_FOUND",
                "error_type": "FileNotFoundError",
                "error": "Script file not found: {}".format(script_path),
            }

        source = script_path.read_text(encoding="utf-8-sig")
        start_t = time.monotonic()
        self._exec_count += 1
        label = undo_label or "nx-proxy file: {}".format(script_path.name)

        try:
            # Detect whether the script is a standard `def main(): ...` + optional
            # simple `if __name__ == "__main__": main()` guard so we can capture
            # main()'s return value without executing it twice.
            tree = ast.parse(source, str(script_path), "exec")
        except SyntaxError as exc:
            elapsed_ms = round((time.monotonic() - start_t) * 1000.0, 2)
            return {
                "ok": False,
                "file": str(script_path),
                "error_code": "SYNTAX_ERROR",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "stdout": "",
                "stderr": "",
                "rolled_back": False,
                "duration_ms": elapsed_ms,
            }
        has_zero_arg_main = False
        has_only_simple_main_guard = True
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name == "main":
                req_args = len(node.args.args) - len(node.args.defaults)
                if req_args == 0:
                    has_zero_arg_main = True
            elif isinstance(node, ast.If):
                # Check if this is an `if __name__ == "__main__":` block with custom logic
                cond = node.test
                is_name_guard = (
                    isinstance(cond, ast.Compare)
                    and isinstance(cond.left, ast.Name)
                    and cond.left.id == "__name__"
                )
                if is_name_guard:
                    is_simple_call = (
                        len(node.body) == 1
                        and isinstance(node.body[0], ast.Expr)
                        and isinstance(node.body[0].value, ast.Call)
                        and isinstance(node.body[0].value.func, ast.Name)
                        and node.body[0].value.func.id == "main"
                        and not node.body[0].value.args
                        and not node.body[0].value.keywords
                    )
                    if not is_simple_call:
                        has_only_simple_main_guard = False

        invoke_main_directly = bool(call_main and has_zero_arg_main and has_only_simple_main_guard)

        ns: Dict[str, Any] = {
            "__name__": "__nx_proxy_file__" if invoke_main_directly else ("__main__" if call_main else "__nx_proxy_file__"),
            "__file__": str(script_path),
            "__builtins__": __builtins__,
        }
        self._refresh_nx_bindings(ns)

        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        mark_id = None
        rolled_back = False

        old_argv = sys.argv
        script_dir = str(script_path.parent)
        added_sys_path = False

        try:
            with self._ui_lock_guard(lock_ui):
                if undo_mark:
                    mark_id = self._set_undo_mark(label)

                if script_dir not in sys.path:
                    sys.path.insert(0, script_dir)
                    added_sys_path = True

                sys.argv = [str(script_path)] + (list(args) if args else [])

                with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                    compiled = compile(tree, str(script_path), "exec")
                    exec(compiled, ns, ns)  # noqa: S102
                    ret = None
                    if invoke_main_directly and "main" in ns and callable(ns["main"]):
                        ret = ns["main"]()

                elapsed_ms = round((time.monotonic() - start_t) * 1000.0, 2)
                return {
                    "ok": True,
                    "file": str(script_path),
                    "result": serialize_value(ret if ret is not None else ns.get("result")),
                    "stdout": stdout_buf.getvalue(),
                    "stderr": stderr_buf.getvalue(),
                    "undo_mark": serialize_value(mark_id) if mark_id is not None else None,
                    "undo_label": label if mark_id is not None else None,
                    "duration_ms": elapsed_ms,
                }
        except NXBusyError as exc:
            elapsed_ms = round((time.monotonic() - start_t) * 1000.0, 2)
            return {
                "ok": False,
                "error_code": "NX_UI_BUSY",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "stdout": stdout_buf.getvalue(),
                "stderr": stderr_buf.getvalue(),
                "duration_ms": elapsed_ms,
            }
        except BaseException as exc:  # noqa: BLE001
            if rollback_on_error and mark_id is not None:
                session = self.get_session()
                if session is not None:
                    try:
                        session.UndoToMark(mark_id, label)
                        rolled_back = True
                    except Exception:
                        rolled_back = False

            elapsed_ms = round((time.monotonic() - start_t) * 1000.0, 2)
            return {
                "ok": False,
                "file": str(script_path),
                "error_code": "EXECUTION_ERROR",
                "error_type": type(exc).__name__,
                "error": str(exc),
                "traceback": traceback.format_exc(),
                "stdout": stdout_buf.getvalue(),
                "stderr": stderr_buf.getvalue(),
                "rolled_back": rolled_back,
                "duration_ms": elapsed_ms,
            }
        finally:
            sys.argv = old_argv
            if added_sys_path:
                try:
                    sys.path.remove(script_dir)
                except ValueError:
                    pass

    # ------------------------------------------------------------------
    # Session & Part Inspection
    # ------------------------------------------------------------------

    def health_info(self, host: str, port: int, mode: str, queue_depth: int) -> Dict[str, Any]:
        session = self.get_session()
        work_part = None
        if session is not None:
            parts = _safe_getattr(session, "Parts")
            wp = _safe_getattr(parts, "Work") if parts is not None else None
            if wp is not None:
                work_part = _safe_getattr(wp, "Leaf") or _safe_getattr(wp, "FullPath")

        return {
            "ok": True,
            "proxy_version": __version__,
            "nx_available": session is not None,
            "nx_version": self._nx_version(),
            "is_batch": self._is_batch(),
            "python_version": sys.version.split()[0],
            "pid": os.getpid(),
            "host": host,
            "port": port,
            "dispatch_mode": mode,
            "queue_depth": queue_depth,
            "work_part": work_part,
            "exec_count": self._exec_count,
            "uptime_seconds": round(time.time() - self._started_at, 2),
        }

    def session_info(self) -> Dict[str, Any]:
        session = self.get_session()
        if session is None:
            return {
                "ok": False,
                "error_code": "NX_UNAVAILABLE",
                "error": "NXOpen.Session is not available in this runtime.",
            }

        parts_coll = _safe_getattr(session, "Parts")
        work_part = _safe_getattr(parts_coll, "Work") if parts_coll is not None else None
        display_part = _safe_getattr(parts_coll, "Display") if parts_coll is not None else None

        open_parts: List[Dict[str, Any]] = []
        if parts_coll is not None:
            try:
                for part in parts_coll:
                    open_parts.append(
                        {
                            "leaf": _safe_getattr(part, "Leaf"),
                            "full_path": _safe_getattr(part, "FullPath"),
                            "tag": _safe_getattr(part, "Tag"),
                            "is_work": work_part is not None and _safe_getattr(part, "Tag") == _safe_getattr(work_part, "Tag"),
                            "is_display": display_part is not None and _safe_getattr(part, "Tag") == _safe_getattr(display_part, "Tag"),
                        }
                    )
            except Exception:
                pass

        lock_status = None
        ui = self.get_ui()
        if ui is not None and hasattr(ui, "AskLockStatus"):
            try:
                lock_status = str(ui.AskLockStatus())
            except Exception:
                pass

        app_name = None
        if hasattr(session, "ApplicationName"):
            app_name = _safe_getattr(session, "ApplicationName")

        return {
            "ok": True,
            "nx_version": self._nx_version(),
            "is_batch": self._is_batch(),
            "application": app_name,
            "ui_lock_status": lock_status,
            "work_part": {
                "leaf": _safe_getattr(work_part, "Leaf"),
                "full_path": _safe_getattr(work_part, "FullPath"),
                "tag": _safe_getattr(work_part, "Tag"),
            }
            if work_part is not None
            else None,
            "display_part": {
                "leaf": _safe_getattr(display_part, "Leaf"),
                "full_path": _safe_getattr(display_part, "FullPath"),
                "tag": _safe_getattr(display_part, "Tag"),
            }
            if display_part is not None
            else None,
            "open_parts": open_parts,
            "tracked_undo_marks": len(self._undo_marks),
        }

    def part_info(
        self,
        part_name: Optional[str] = None,
        detail: str = "summary",
        max_items: int = 200,
    ) -> Dict[str, Any]:
        session = self.get_session()
        if session is None:
            return {
                "ok": False,
                "error_code": "NX_UNAVAILABLE",
                "error": "NXOpen.Session is not available in this runtime.",
            }

        parts_coll = _safe_getattr(session, "Parts")
        target_part = None
        if part_name:
            try:
                for p in parts_coll:
                    if _safe_getattr(p, "Leaf") == part_name or _safe_getattr(p, "FullPath") == part_name:
                        target_part = p
                        break
            except Exception:
                pass
        else:
            target_part = _safe_getattr(parts_coll, "Work") if parts_coll is not None else None

        if target_part is None:
            return {
                "ok": False,
                "error_code": "NO_WORK_PART",
                "error": "No matching or active work part in the NX session.",
            }

        bodies: List[Dict[str, Any]] = []
        try:
            for idx, b in enumerate(_safe_getattr(target_part, "Bodies", []) or []):
                if idx >= max_items:
                    break
                bodies.append(
                    {
                        "tag": _safe_getattr(b, "Tag"),
                        "name": _safe_getattr(b, "Name"),
                        "journal_id": _safe_getattr(b, "JournalIdentifier"),
                        "is_solid": _safe_getattr(b, "IsSolidBody"),
                        "is_sheet": _safe_getattr(b, "IsSheetBody"),
                        "layer": _safe_getattr(b, "Layer"),
                    }
                )
        except Exception:
            pass

        features: List[Dict[str, Any]] = []
        try:
            for idx, f in enumerate(_safe_getattr(target_part, "Features", []) or []):
                if idx >= max_items:
                    break
                features.append(
                    {
                        "tag": _safe_getattr(f, "Tag"),
                        "name": _safe_getattr(f, "Name"),
                        "feature_type": _safe_getattr(f, "FeatureType"),
                        "journal_id": _safe_getattr(f, "JournalIdentifier"),
                        "suppressed": _safe_getattr(f, "Suppressed"),
                        "timestamp": _safe_getattr(f, "Timestamp"),
                    }
                )
        except Exception:
            pass

        sketches: List[Dict[str, Any]] = []
        try:
            for idx, s in enumerate(_safe_getattr(target_part, "Sketches", []) or []):
                if idx >= max_items:
                    break
                sketches.append(
                    {
                        "tag": _safe_getattr(s, "Tag"),
                        "name": _safe_getattr(s, "Name"),
                        "journal_id": _safe_getattr(s, "JournalIdentifier"),
                        "is_active": _safe_getattr(s, "IsActive"),
                    }
                )
        except Exception:
            pass

        expressions: List[Dict[str, Any]] = []
        try:
            for idx, e in enumerate(_safe_getattr(target_part, "Expressions", []) or []):
                if idx >= max_items:
                    break
                expr_entry: Dict[str, Any] = {
                    "name": _safe_getattr(e, "Name"),
                    "equation": _safe_getattr(e, "Equation"),
                    "right_hand_side": _safe_getattr(e, "RightHandSide"),
                    "type": _safe_getattr(e, "Type"),
                }
                if detail == "full":
                    expr_entry["value"] = _safe_getattr(e, "Value")
                    units_obj = _safe_getattr(e, "Units")
                    expr_entry["units"] = _safe_getattr(units_obj, "Abbreviation") if units_obj is not None else None
                expressions.append(expr_entry)
        except Exception:
            pass

        components: List[Dict[str, Any]] = []
        try:
            ca = _safe_getattr(target_part, "ComponentAssembly")
            root = _safe_getattr(ca, "RootComponent") if ca is not None else None
            if root is not None:
                stack = [(root, 0)]
                while stack and len(components) < max_items:
                    comp, depth = stack.pop()
                    children = []
                    try:
                        children = list(comp.GetChildren())
                    except Exception:
                        pass
                    components.append(
                        {
                            "name": _safe_getattr(comp, "Name"),
                            "display_name": _safe_getattr(comp, "DisplayName"),
                            "tag": _safe_getattr(comp, "Tag"),
                            "depth": depth,
                            "suppressed": _safe_getattr(comp, "IsSuppressed"),
                            "child_count": len(children),
                        }
                    )
                    for child in reversed(children):
                        stack.append((child, depth + 1))
        except Exception:
            pass

        return {
            "ok": True,
            "part": {
                "leaf": _safe_getattr(target_part, "Leaf"),
                "full_path": _safe_getattr(target_part, "FullPath"),
                "tag": _safe_getattr(target_part, "Tag"),
                "units": str(_safe_getattr(target_part, "PartUnits")),
            },
            "counts": {
                "bodies": len(bodies),
                "features": len(features),
                "sketches": len(sketches),
                "expressions": len(expressions),
                "components": len(components),
            },
            "bodies": bodies,
            "features": features,
            "sketches": sketches,
            "expressions": expressions,
            "components": components,
        }

    # ------------------------------------------------------------------
    # Live NXOpen API Introspection
    # ------------------------------------------------------------------

    def introspect(
        self,
        symbol: str,
        include_private: bool = False,
        max_members: int = 200,
    ) -> Dict[str, Any]:
        """Inspect a live NXOpen/Python symbol (module, class, method, property)."""
        if not symbol or not isinstance(symbol, str):
            raise ValueError("`symbol` must be a non-empty dotted symbol name.")

        obj = self._resolve_symbol(symbol)
        doc = inspect.getdoc(obj) or ""

        signature = None
        if callable(obj):
            try:
                signature = str(inspect.signature(obj))
            except Exception:
                signature = None

        members: List[Dict[str, Any]] = []
        raw_names = dir(obj)
        for name in raw_names:
            if not include_private and name.startswith("_"):
                continue
            if len(members) >= max_members:
                break
            member_kind = "attribute"
            member_sig = None
            member_doc = ""
            try:
                val = getattr(obj, name)
                if inspect.isclass(val):
                    member_kind = "class"
                elif inspect.ismodule(val):
                    member_kind = "module"
                elif callable(val):
                    member_kind = "method"
                    try:
                        member_sig = str(inspect.signature(val))
                    except Exception:
                        pass
                elif isinstance(val, property) or type(val).__name__ == "getset_descriptor":
                    member_kind = "property"
                else:
                    member_kind = type(val).__name__
                mdoc = inspect.getdoc(val) or ""
                if mdoc:
                    member_doc = mdoc.splitlines()[0][:200]
            except Exception:
                member_kind = "property"
            members.append(
                {
                    "name": name,
                    "kind": member_kind,
                    "signature": member_sig,
                    "summary": member_doc,
                }
            )

        return {
            "ok": True,
            "symbol": symbol,
            "type": type(obj).__name__,
            "signature": signature,
            "doc": doc[:6000],
            "member_count": len(raw_names),
            "members": members,
        }

    def _resolve_symbol(self, symbol: str) -> Any:
        parts = symbol.split(".")
        # 1. Try importing longest module prefix (handles NXOpen.Features, NXOpen.UF, etc.)
        obj = None
        consumed = 0
        for end in range(len(parts), 0, -1):
            mod_name = ".".join(parts[:end])
            try:
                obj = importlib.import_module(mod_name)
                consumed = end
                break
            except Exception:
                continue

        # 2. Fallback to persistent namespace lookup
        if obj is None:
            self._refresh_nx_bindings(self._namespace)
            if parts[0] in self._namespace:
                obj = self._namespace[parts[0]]
                consumed = 1
            else:
                raise LookupError("Could not resolve symbol '{}'.".format(symbol))

        for attr in parts[consumed:]:
            obj = getattr(obj, attr)
        return obj

    # ------------------------------------------------------------------
    # Viewport Screenshot / Image Export
    # ------------------------------------------------------------------

    def screenshot(
        self,
        output_path: Optional[str] = None,
        image_format: str = "png",
        background: str = "original",
        include_base64: bool = False,
        enhance_edges: bool = False,
    ) -> Dict[str, Any]:
        """Export the current NX graphics window as an image."""
        if self._is_batch():
            return {
                "ok": False,
                "error_code": "BATCH_MODE",
                "error": "Viewport screenshot requires an interactive NX graphics session (not batch mode).",
            }

        ui = self.get_ui()
        if ui is None:
            return {
                "ok": False,
                "error_code": "NX_UNAVAILABLE",
                "error": "NXOpen.UI is not available.",
            }

        fmt = image_format.lower().lstrip(".")
        if fmt == "jpeg":
            fmt = "jpg"
        if fmt not in ("png", "jpg", "bmp", "gif", "tiff"):
            raise ValueError("Unsupported image format: {}".format(image_format))

        if output_path:
            out_file = Path(output_path).expanduser().resolve()
            out_file.parent.mkdir(parents=True, exist_ok=True)
        else:
            out_dir = Path(tempfile.gettempdir()) / "nx-proxy-screenshots"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_file = out_dir / "nx_viewport_{}.{}".format(int(time.time() * 1000), fmt)

        with self._ui_lock_guard(True):
            builder = None
            try:
                builder = ui.CreateImageExportBuilder()
                builder_cls = type(builder)
                file_formats = _safe_getattr(builder_cls, "FileFormats")
                bg_options = _safe_getattr(builder_cls, "BackgroundOptions")
                if file_formats is None or bg_options is None:
                    import NXOpen.Gateway  # type: ignore

                    file_formats = NXOpen.Gateway.ImageExportBuilder.FileFormats
                    bg_options = NXOpen.Gateway.ImageExportBuilder.BackgroundOptions

                fmt_enum = {
                    "png": file_formats.Png,
                    "jpg": file_formats.Jpg,
                    "bmp": file_formats.Bmp,
                    "gif": file_formats.Gif,
                    "tiff": file_formats.Tiff,
                }[fmt]
                bg_enum = {
                    "original": bg_options.Original,
                    "custom": bg_options.CustomColor,
                    "transparent": bg_options.Transparent,
                }.get(background.lower(), bg_options.Original)

                builder.FileFormat = fmt_enum
                builder.FileName = str(out_file)
                builder.BackgroundOption = bg_enum
                builder.EnhanceEdges = bool(enhance_edges)
                builder.Commit()
            finally:
                if builder is not None:
                    try:
                        builder.Destroy()
                    except Exception:
                        pass

        if not out_file.exists():
            return {
                "ok": False,
                "error_code": "SCREENSHOT_FAILED",
                "error": "NX completed ImageExportBuilder but file was not created: {}".format(out_file),
            }

        data_bytes = out_file.read_bytes()
        resp: Dict[str, Any] = {
            "ok": True,
            "path": str(out_file),
            "format": fmt,
            "size_bytes": len(data_bytes),
        }
        if include_base64:
            resp["base64"] = base64.b64encode(data_bytes).decode("ascii")
        return resp

    # ------------------------------------------------------------------
    # Undo
    # ------------------------------------------------------------------

    def undo(self, steps: int = 1, mark_id: Any = None) -> Dict[str, Any]:
        """Undo to the last tracked nx-proxy undo mark (or N visible marks)."""
        session = self.get_session()
        if session is None:
            return {
                "ok": False,
                "error_code": "NX_UNAVAILABLE",
                "error": "NXOpen.Session is not available.",
            }

        with self._ui_lock_guard(True):
            if mark_id is not None:
                session.UndoToMark(mark_id, None)
                return {"ok": True, "undone_to_mark": serialize_value(mark_id)}

            if self._undo_marks:
                popped = None
                for _ in range(max(1, int(steps))):
                    if not self._undo_marks:
                        break
                    popped = self._undo_marks.pop()
                if popped is not None:
                    session.UndoToMark(popped["mark_id"], popped["label"])
                    return {
                        "ok": True,
                        "undone_label": popped["label"],
                        "remaining_marks": len(self._undo_marks),
                    }

            # Fallback to NX's native visible undo mark
            if int(steps) <= 1:
                session.UndoToLastVisibleMark()
            else:
                session.UndoLastNVisibleMarks(int(steps))
            return {"ok": True, "undone_steps": int(steps), "remaining_marks": len(self._undo_marks)}
