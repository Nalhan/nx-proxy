"""End-to-end integration test against a live Siemens NX session via run_journal.exe.

Spawns `run_journal.exe nx_plugin/nx_proxy_foreground.py` on an ephemeral port,
executes real NXOpen commands (creates a part, builds a 3D solid block, inspects
features/bodies, tests rollback_on_error, introspects NXOpen APIs, runs an
external script via CLI), and cleanly shuts down the NX bridge.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from nx_proxy.client import NXConnectionError, NXProxyClient

REPO_ROOT = Path(__file__).resolve().parent.parent


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _run_journal_exe() -> Path | None:
    base = os.environ.get("UGII_BASE_DIR")
    if not base:
        return None
    exe = Path(base) / "NXBIN" / "run_journal.exe"
    return exe if exe.is_file() else None


class LiveNXIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(_run_journal_exe() is not None, "Siemens NX (UGII_BASE_DIR) is not installed")
    def test_end_to_end_live_nx(self) -> None:
        run_journal = _run_journal_exe()
        assert run_journal is not None

        port = _find_free_port()
        token = "live-nx-test-token"

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            state_file = tmp_path / "session.json"
            part_path = tmp_path / "nx_proxy_test.prt"

            env = dict(os.environ)
            env["NX_PROXY_HOST"] = "127.0.0.1"
            env["NX_PROXY_PORT"] = str(port)
            env["NX_PROXY_TOKEN"] = token
            env["NX_PROXY_STATE_FILE"] = str(state_file)

            fg_script = REPO_ROOT / "nx_plugin" / "nx_proxy_foreground.py"
            proc = subprocess.Popen(
                [str(run_journal), str(fg_script)],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

            client = NXProxyClient(
                host="127.0.0.1",
                port=port,
                token=token,
                timeout=30.0,
                state_file=state_file,
            )

            try:
                # 1. Wait for NX bridge to come up
                deadline = time.time() + 30.0
                health = None
                while time.time() < deadline:
                    if proc.poll() is not None:
                        out, err = proc.communicate(timeout=5)
                        self.fail("run_journal exited early (code={}):\nSTDOUT:\n{}\nSTDERR:\n{}".format(proc.returncode, out, err))
                    try:
                        health = client.health(timeout=2.0)
                        if health.get("ok"):
                            break
                    except NXConnectionError:
                        time.sleep(0.3)

                self.assertIsNotNone(health, "Timed out waiting for live NX bridge /health")
                self.assertTrue(health["ok"])
                self.assertTrue(health["nx_available"])
                self.assertTrue(health["nx_version"])

                # 2. Create a new millimeter part inside the live NX session
                create_part_code = (
                    "import NXOpen\n"
                    "part = theSession.Parts.NewDisplay({!r}, NXOpen.Part.Units.Millimeters)\n"
                    "theSession.Parts.SetWork(part)\n"
                    "part.Leaf\n"
                ).format(str(part_path))
                r_part = client.execute(create_part_code, undo_mark=False)
                self.assertTrue(r_part["ok"], r_part)
                self.assertEqual(r_part["result"], "nx_proxy_test")

                # 3. Execute examples/create_block.py directly through the CLI
                cli_proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "nx_proxy",
                        "--json",
                        "run",
                        str(REPO_ROOT / "examples" / "create_block.py"),
                    ],
                    env=env,
                    cwd=str(REPO_ROOT),
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr + "\n" + cli_proc.stdout)
                cli_json = json.loads(cli_proc.stdout)
                self.assertTrue(cli_json["ok"], cli_json)
                self.assertEqual(cli_json["result"]["body_count"], 1)

                # 4. Inspect work part via /part
                pinfo = client.part_info(detail="full")
                self.assertTrue(pinfo["ok"], pinfo)
                self.assertEqual(pinfo["counts"]["bodies"], 1)
                self.assertGreaterEqual(pinfo["counts"]["features"], 1)

                # 5. Verify rollback_on_error actually undoes NX geometry changes
                bad_code = (
                    "import NXOpen\n"
                    "b = workPart.Features.CreateBlockFeatureBuilder(NXOpen.Features.Feature.Null)\n"
                    "b.Type = NXOpen.Features.BlockFeatureBuilder.Types.OriginAndEdgeLengths\n"
                    "b.SetOriginAndLengths(NXOpen.Point3d(200.0, 0.0, 0.0), '10', '10', '10')\n"
                    "b.BooleanOption.Type = NXOpen.GeometricUtilities.BooleanOperation.BooleanType.Create\n"
                    "b.Commit()\n"
                    "b.Destroy()\n"
                    "raise RuntimeError('intentional failure after creating second block')\n"
                )
                r_fail = client.execute(bad_code, rollback_on_error=True)
                self.assertFalse(r_fail["ok"])
                self.assertTrue(r_fail["rolled_back"])

                # Still only 1 body because NX rolled back to the undo mark!
                pinfo_after = client.part_info()
                self.assertEqual(pinfo_after["counts"]["bodies"], 1)

                # 6. Live NXOpen API introspection
                intro = client.introspect("NXOpen.Features.BlockFeatureBuilder")
                self.assertTrue(intro["ok"], intro)
                member_names = {m["name"] for m in intro["members"]}
                self.assertIn("SetOriginAndLengths", member_names)

                # 7. Verify all high-level `nx_proxy.cad` native-feature examples live in NX
                for example_name in ("cad_flange.py", "cad_enclosure.py", "cad_pulley.py"):
                    res_ex = client.run_file(str(REPO_ROOT / "examples" / example_name), undo_mark=False)
                    self.assertTrue(res_ex["ok"], "{} failed: {}".format(example_name, res_ex))
                    self.assertIn("bbox", res_ex["result"])

                res_adv = client.run_file(str(REPO_ROOT / "examples" / "cad_advanced_showcase.py"), undo_mark=False)
                self.assertTrue(res_adv["ok"], "cad_advanced_showcase.py failed: {}".format(res_adv))
                self.assertTrue(res_adv["result"]["stl_exists"])
                self.assertGreater(res_adv["result"]["mass_props"]["volume_mm3"], 0.0)
                self.assertGreaterEqual(res_adv["result"]["side_x_faces"], 1)
                self.assertGreaterEqual(res_adv["result"]["cyl_faces"], 1)
                self.assertGreaterEqual(res_adv["result"]["top_edges"], 1)
                self.assertGreaterEqual(res_adv["result"]["horiz_z0_edges"], 1)

                # Verify cad.describe_body() works cleanly on the last built body
                desc = client.eval("cad.describe_body()")
                self.assertTrue(desc["ok"], desc)
                self.assertGreater(len(desc["result"]["planar_faces"]), 0)

                # 8. Clean shutdown
                shut = client.shutdown()
                self.assertTrue(shut["ok"])
                out, err = proc.communicate(timeout=15)
                self.assertEqual(proc.returncode, 0, "STDOUT:\n{}\nSTDERR:\n{}".format(out, err))
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()


if __name__ == "__main__":
    unittest.main()
