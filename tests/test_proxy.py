"""Unit and integration tests for nx-proxy (runs without Siemens NX)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from nx_proxy.bridge.dispatcher import (
    DirectDispatcher,
    DispatchTimeoutError,
    ForegroundPumpDispatcher,
    Win32MessageDispatcher,
    pump_win32_messages,
)
from nx_proxy.bridge.executor import NXExecutor
from nx_proxy.bridge.serializer import serialize_value
from nx_proxy.bridge.server import NXBridgeServer
from nx_proxy.client import NXProxyClient


class _FakePoint3d:
    def __init__(self, x: float, y: float, z: float) -> None:
        self.X = x
        self.Y = y
        self.Z = z


class _FakeBody:
    def __init__(self, tag: int, name: str) -> None:
        self.Tag = tag
        self.Name = name
        self.JournalIdentifier = "BODY({})".format(tag)
        self.IsSolidBody = True
        self.IsSheetBody = False
        self.Layer = 1


class _FakePart:
    def __init__(self, leaf: str) -> None:
        self.Tag = 101
        self.Leaf = leaf
        self.FullPath = "C:\\temp\\{}.prt".format(leaf)
        self.PartUnits = "Millimeters"
        self.Bodies = [_FakeBody(201, "MainBlock")]
        self.Features = []
        self.Sketches = []
        self.Expressions = []
        self.ComponentAssembly = SimpleNamespace(RootComponent=None)


class _FakeUI:
    class Status:
        Lock = 1
        Unlock = 2

    def __init__(self) -> None:
        self.locked = False
        self.lock_calls = 0
        self.unlock_calls = 0

    def AskLockStatus(self) -> int:
        return self.Status.Lock if self.locked else self.Status.Unlock

    def LockAccess(self) -> None:
        if self.locked:
            raise RuntimeError("Already locked")
        self.locked = True
        self.lock_calls += 1

    def UnlockAccess(self) -> None:
        self.locked = False
        self.unlock_calls += 1


class _FakeSession:
    class MarkVisibility:
        Visible = 0
        Invisible = 1

    def __init__(self) -> None:
        self.IsBatch = False
        self.ApplicationName = "UG_APP_MODELING"
        self._part = _FakePart("widget")
        self.Parts = _FakePartCollection(self._part)
        self.LogFile = SimpleNamespace(WriteLine=lambda s: None)
        self._next_mark = 1
        self.undo_calls = []

    def GetEnvironmentVariableValue(self, key: str) -> str:
        if key == "NX_FULL_VERSION":
            return "v2412.0.0.1000-mock"
        return ""

    def SetUndoMark(self, visibility: int, name: str) -> int:
        mark = self._next_mark
        self._next_mark += 1
        return mark

    def UndoToMark(self, mark_id: int, name: str) -> None:
        self.undo_calls.append((mark_id, name))

    def UndoToLastVisibleMark(self) -> None:
        self.undo_calls.append(("last", None))


class _FakePartCollection:
    def __init__(self, part: _FakePart) -> None:
        self.Work = part
        self.Display = part
        self._parts = [part]

    def __iter__(self):
        return iter(self._parts)


class _FakeNXOpenModule:
    Session = _FakeSession


class SerializerTests(unittest.TestCase):
    def test_primitives_and_special_floats(self) -> None:
        self.assertEqual(serialize_value({"a": 1, "b": True, "c": None}), {"a": 1, "b": True, "c": None})
        self.assertEqual(serialize_value(float("nan")), "NaN")
        self.assertEqual(serialize_value(float("inf")), "Infinity")

    def test_nx_objects_and_cycles(self) -> None:
        pt = serialize_value(_FakePoint3d(1.0, 2.0, 3.0))
        self.assertEqual((pt["x"], pt["y"], pt["z"]), (1.0, 2.0, 3.0))

        body = serialize_value(_FakeBody(42, "Plate"))
        self.assertEqual(body["tag"], 42)
        self.assertEqual(body["name"], "Plate")
        self.assertEqual(body["journal_id"], "BODY(42)")

        cyclic = []
        cyclic.append(cyclic)
        res = serialize_value(cyclic)
        self.assertIn("__circular__", res[0])


class DispatcherTests(unittest.TestCase):
    def test_foreground_pump_runs_on_pump_thread(self) -> None:
        disp = ForegroundPumpDispatcher(pump_ui=False, poll_interval=0.005)
        pump_thread_id = []
        ready = threading.Event()

        def run_pump() -> None:
            pump_thread_id.append(threading.get_ident())
            ready.set()
            disp.serve_forever()

        t = threading.Thread(target=run_pump, daemon=True)
        t.start()
        ready.wait(timeout=2.0)
        time.sleep(0.02)

        try:
            caller_tid = threading.get_ident()
            exec_tid = disp.submit(lambda: threading.get_ident(), timeout=2.0)
            self.assertEqual(exec_tid, pump_thread_id[0])
            self.assertNotEqual(exec_tid, caller_tid)
        finally:
            disp.stop()
            t.join(timeout=2.0)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only test")
    def test_win32_message_dispatcher_executes_on_window_thread(self) -> None:
        owner_tid = []
        dispatcher_holder = []
        ready = threading.Event()
        stop_loop = threading.Event()

        def ui_thread() -> None:
            owner_tid.append(threading.get_ident())
            disp = Win32MessageDispatcher(use_fallback_timer=False)
            dispatcher_holder.append(disp)
            ready.set()
            while not stop_loop.is_set():
                pump_win32_messages()
                time.sleep(0.005)
            disp.stop()
            pump_win32_messages()

        t = threading.Thread(target=ui_thread, daemon=True)
        t.start()
        self.assertTrue(ready.wait(timeout=3.0))
        disp = dispatcher_holder[0]

        try:
            exec_tid = disp.submit(lambda: threading.get_ident(), timeout=3.0)
            self.assertEqual(exec_tid, owner_tid[0])
            self.assertNotEqual(exec_tid, threading.get_ident())
        finally:
            stop_loop.set()
            t.join(timeout=3.0)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only test")
    def test_win32_timer_server_runs_single_threaded_on_ui_thread(self) -> None:
        owner_tid = []
        port_holder = []
        ready = threading.Event()
        stop_loop = threading.Event()

        def ui_thread() -> None:
            owner_tid.append(threading.get_ident())
            srv = NXBridgeServer(
                host="127.0.0.1",
                port=0,
                mode="win32_timer",
                executor=NXExecutor(nxopen_module=_FakeNXOpenModule, session_override=_FakeSession()),
                write_state=False,
                poll_interval_ms=10,
            )
            info = srv.start()
            port_holder.append(info["port"])
            ready.set()
            while not stop_loop.is_set() and srv.is_running:
                pump_win32_messages()
                time.sleep(0.005)
            srv.stop()
            pump_win32_messages()

        t = threading.Thread(target=ui_thread, daemon=True)
        t.start()
        self.assertTrue(ready.wait(timeout=3.0))
        client = NXProxyClient(host="127.0.0.1", port=port_holder[0], timeout=5.0)

        try:
            h = client.health()
            self.assertTrue(h["ok"])
            self.assertEqual(h["dispatch_mode"], "win32_timer")

            r = client.execute("import threading\nthreading.get_ident()")
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["result"], owner_tid[0])
            self.assertNotEqual(r["result"], threading.get_ident())

            shut = client.shutdown()
            self.assertTrue(shut["ok"])
        finally:
            stop_loop.set()
            t.join(timeout=3.0)

    def test_timeout_cancels_pending_job(self) -> None:
        disp = ForegroundPumpDispatcher(pump_ui=False)
        # Submit from a non-main thread while serve_forever is not running
        err_holder = []

        def worker() -> None:
            try:
                disp.submit(lambda: 123, timeout=0.05)
            except BaseException as exc:  # noqa: BLE001
                err_holder.append(exc)

        t = threading.Thread(target=worker)
        t.start()
        t.join(timeout=2.0)
        disp.stop()
        self.assertEqual(len(err_holder), 1)
        self.assertIsInstance(err_holder[0], DispatchTimeoutError)


class ExecutorAndServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_file = Path(self.tmp.name) / "session.json"
        self.fake_session = _FakeSession()
        self.fake_ui = _FakeUI()
        self.executor = NXExecutor(
            nxopen_module=_FakeNXOpenModule,
            session_override=self.fake_session,
            ui_override=self.fake_ui,
        )
        self.server = NXBridgeServer(
            host="127.0.0.1",
            port=0,
            token="secret-test-token",
            dispatcher=DirectDispatcher(),
            executor=self.executor,
            state_file=self.state_file,
            write_state=True,
        )
        info = self.server.start()
        self.port = info["port"]
        self.client = NXProxyClient(
            host="127.0.0.1",
            port=self.port,
            token="secret-test-token",
            state_file=self.state_file,
        )

    def tearDown(self) -> None:
        self.server.stop()
        self.tmp.cleanup()

    def test_auth_required(self) -> None:
        bad_client = NXProxyClient(host="127.0.0.1", port=self.port, token="wrong")
        resp = bad_client.health()
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["error_code"], "UNAUTHORIZED")

    def test_health_session_and_part(self) -> None:
        h = self.client.health()
        self.assertTrue(h["ok"])
        self.assertEqual(h["nx_version"], "v2412.0.0.1000-mock")
        self.assertEqual(h["work_part"], "widget")

        s = self.client.session()
        self.assertTrue(s["ok"])
        self.assertEqual(len(s["open_parts"]), 1)

        p = self.client.part_info()
        self.assertTrue(p["ok"])
        self.assertEqual(p["counts"]["bodies"], 1)
        self.assertEqual(p["bodies"][0]["name"], "MainBlock")

    def test_exec_persistent_namespace_and_ast_return(self) -> None:
        r1 = self.client.execute("x = 21\nprint('hello from nx')\nx * 2")
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["result"], 42)
        self.assertIn("hello from nx", r1["stdout"])
        self.assertEqual(self.fake_ui.lock_calls, 1)
        self.assertEqual(self.fake_ui.unlock_calls, 1)

        r2 = self.client.eval("x + 8")
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["result"], 29)

        self.client.reset()
        r3 = self.client.eval("x")
        self.assertFalse(r3["ok"])
        self.assertEqual(r3["error_type"], "NameError")

    def test_rollback_on_error_and_undo(self) -> None:
        r = self.client.execute("raise ValueError('boom')", rollback_on_error=True)
        self.assertFalse(r["ok"])
        self.assertTrue(r["rolled_back"])
        self.assertEqual(len(self.fake_session.undo_calls), 1)

        r_ok = self.client.execute("a = 1", undo_label="custom-step")
        self.assertTrue(r_ok["ok"])
        u = self.client.undo()
        self.assertTrue(u["ok"])
        self.assertEqual(u["undone_label"], "custom-step")

    def test_ui_busy_detection(self) -> None:
        self.fake_ui.locked = True
        try:
            r = self.client.execute("1 + 1")
            self.assertFalse(r["ok"])
            self.assertEqual(r["error_code"], "NX_UI_BUSY")
        finally:
            self.fake_ui.locked = False

    def test_run_file_captures_main_return_and_args(self) -> None:
        script = Path(self.tmp.name) / "sample_job.py"
        script.write_text(
            "import sys\n"
            "def main():\n"
            "    print('args:', sys.argv[1:])\n"
            "    return {'part': workPart.Leaf, 'argc': len(sys.argv) - 1}\n"
            "if __name__ == '__main__':\n"
            "    main()\n",
            encoding="utf-8",
        )
        res = self.client.run_file(str(script), args=["foo", "bar"])
        self.assertTrue(res["ok"])
        self.assertIn("args: ['foo', 'bar']", res["stdout"])
        self.assertEqual(res["result"], {"part": "widget", "argc": 2})

    def test_cli_run_and_status(self) -> None:
        script = Path(self.tmp.name) / "cli_script.py"
        script.write_text(
            "def main():\n"
            "    print('cli ran ok')\n"
            "    return workPart.Leaf\n"
            "if __name__ == '__main__':\n"
            "    main()\n",
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["NX_PROXY_TOKEN"] = "secret-test-token"
        env["NX_PROXY_STATE_FILE"] = str(self.state_file)
        env.pop("NX_PROXY_PORT", None)
        proc = subprocess.run(
            [sys.executable, "-m", "nx_proxy", "run", str(script)],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(Path(__file__).resolve().parent.parent),
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("cli ran ok", proc.stdout)
        self.assertIn("widget", proc.stdout)

    def test_introspect(self) -> None:
        res = self.client.introspect("math.sqrt")
        self.assertTrue(res["ok"])
        self.assertIn("square root", res["doc"].lower())

    def test_dotnet_nx_entrypoint_handle_http_request(self) -> None:
        from nx_proxy.bridge import nx_entrypoint

        prev = nx_entrypoint._EXECUTOR
        nx_entrypoint._EXECUTOR = self.executor
        try:
            raw_health = nx_entrypoint.handle_http_request(
                json.dumps({"method": "GET", "path": "/health", "host": "127.0.0.1", "port": 8765})
            )
            env_health = json.loads(raw_health)
            self.assertEqual(env_health["status"], 200)
            self.assertTrue(env_health["body"]["ok"])

            raw_exec = nx_entrypoint.handle_http_request(
                json.dumps(
                    {
                        "method": "POST",
                        "path": "/exec",
                        "body_raw": json.dumps({"code": "6 * 7", "undo_mark": False}),
                    }
                )
            )
            env_exec = json.loads(raw_exec)
            self.assertEqual(env_exec["status"], 200)
            self.assertEqual(env_exec["body"]["result"], 42)
        finally:
            nx_entrypoint._EXECUTOR = prev

    def test_cad_pure_helpers_and_api_cli(self) -> None:
        from nx_proxy import cad

        bc = cad.bolt_circle_points(count=4, pcd=100, z=20)
        self.assertEqual(len(bc), 4)
        self.assertAlmostEqual(bc[0][0], 50.0, places=4)
        self.assertAlmostEqual(bc[0][2], 20.0, places=4)

        rp = cad.rect_pattern_points(dx=80, dy=40, z=10)
        self.assertEqual(len(rp), 4)
        self.assertIn((-40.0, -20.0, 10.0), rp)
        self.assertIn((40.0, 20.0, 10.0), rp)

        proc = subprocess.run(
            [sys.executable, "-m", "nx_proxy", "api"],
            capture_output=True,
            text=True,
            cwd=str(Path(__file__).resolve().parent.parent),
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("cad.counterbore_holes", proc.stdout)
        self.assertIn("cad.revolve_profile", proc.stdout)


if __name__ == "__main__":
    unittest.main()
