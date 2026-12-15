<img src="assets/icon.svg" width="64" height="64" alt="">

# nx-proxy

A zero-dependency Python + lightweight `.NET` proxy that lets AI agents (and scripts) execute Python **NXOpen** scripts directly inside a **live, fully interactive Siemens NX session**—with no "Work in Progress" blocking dialog.

Designed for direct script execution (`python -m nx_proxy run script.py`) rather than MCP.

---

## How It Works

```
AI Agent / Terminal
  │  python -m nx_proxy run my_script.py
  ▼
NXProxyHost.dll  (lightweight .NET startup plugin inside ugraf.exe)
  ├── Runs HttpListener on 127.0.0.1:8765 on a CLR thread (no Python GIL stall, no blocking UI)
  ├── Marshals each request onto NX's main UI thread via WinForms Control.BeginInvoke
  └── Calls NXOpen.Session.Execute("nx_proxy/bridge/nx_entrypoint.py", "handle_http_request", ...)
        │
        ▼
  NX Embedded Python (on NX's Main UI Thread)
    ├── Locks/unlocks NX UI safely (UI.LockAccess / UI.UnlockAccess)
    ├── Sets a visible NX Undo Mark (supports --rollback-on-error and `nx-proxy undo`)
    ├── Runs your Python NXOpen script or inline command
    └── Returns stdout, stderr, serialized return value, and full tracebacks as JSON
```

---

## Prerequisites

1. **Windows 64-bit** with **Siemens NX** installed (tested on NX 2007; auto-configured for NX 1926 through NX 2412+).
2. **`UGII_BASE_DIR` environment variable** set to your NX installation folder (NX's installer normally sets this automatically, e.g. `C:\Program Files\Siemens\NX2007` or `C:\Program Files\Siemens\NX2412`).
3. **Python 3.8+** on your PATH (for running the `nx-proxy` CLI outside NX; zero `pip install` packages required).
4. **Compiler for `NXProxyHost.dll`** (compiled automatically in Step 2):
   - **NX 1926 – NX 2312 (.NET Framework 4.x)**: Uses `C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe` which is already built into Windows. Nothing extra to install.
   - **NX 2406 / NX 2412+ (.NET 8)**: Requires the **.NET 8 SDK** (`dotnet` on PATH). Install from https://dotnet.microsoft.com/download/dotnet/8.0 or via `winget install Microsoft.DotNet.SDK.8`.

---

## Step-by-Step Setup (Exact Commands)

### Step 1: Clone the repository

Open **PowerShell** and run:

```powershell
git clone https://github.com/Nalhan/nx-proxy.git
cd nx-proxy
```

Verify that Windows sees both `python` and `UGII_BASE_DIR`:

```powershell
python --version
echo $env:UGII_BASE_DIR
```

If `$env:UGII_BASE_DIR` is empty, set it to your Siemens NX folder before continuing (adjust the version number to match your install):

```powershell
$env:UGII_BASE_DIR = "C:\Program Files\Siemens\NX2412"
```

### Step 2: Run the automatic installer

From inside the `nx-proxy` folder, run:

```powershell
python -m nx_proxy install
```

This single command does **all** of the following (no admin rights and no edits to `C:\Program Files`):

1. Detects whether your NX installation targets `.NET Framework` (NX ≤ 2312) or `.NET 8` (NX 2406/2412+).
2. Compiles `nx_proxy\host\NXProxyHost.cs` into `nx_plugin\startup\NXProxyHost.dll` against your installed `%UGII_BASE_DIR%\NXBIN\managed\NXOpen.dll`.
3. Signs `NXProxyHost.dll` using `%UGII_BASE_DIR%\NXBIN\SignDotNet.exe` (if you have a `.NET` Author license). If signing is unavailable, the unsigned DLL still runs whenever a `.NET` Author license is available at runtime.
4. Sets your Windows **User** environment variable `UGII_USER_DIR` to `<repo>\nx_plugin` (or, if `UGII_USER_DIR` is already used by another tool, writes `%LOCALAPPDATA%\nx-proxy\custom_dirs.dat` preserving existing entries and sets `UGII_CUSTOM_DIRECTORY_FILE`).

Expected output looks like:

```text
nx-proxy installed (set_ugii_user_dir): UGII_USER_DIR=C:\path\to\nx-proxy\nx_plugin
Built native .NET host DLL: C:\path\to\nx-proxy\nx_plugin\startup\NXProxyHost.dll (signed=True)
Restart Siemens NX to auto-start the non-blocking bridge on http://127.0.0.1:8765.
```

*(Optional)* If you want the short `nx-proxy` command on your PATH instead of typing `python -m nx_proxy`:

```powershell
pip install -e . --no-build-isolation
```

### Step 3: Restart Siemens NX

1. Close any currently open Siemens NX windows.
2. Launch Siemens NX normally.
3. NX automatically loads `nx_plugin\startup\NXProxyHost.dll` during startup and starts listening on `http://127.0.0.1:8765`.
   - Your NX window stays **100% interactive** (no "Work in Progress" dialog).
   - You will also see an **NX Proxy** menu in NX's top menu bar (`Proxy Bridge Status`, `Start Foreground Fallback`, `Stop Proxy Bridge`).

### Step 4: Verify the connection

In PowerShell (inside the `nx-proxy` directory):

```powershell
python -m nx_proxy status
```

Expected output:

```json
{
  "ok": true,
  "proxy_version": "0.1.0",
  "nx_available": true,
  "nx_version": "v2412...",
  "is_batch": false,
  "python_version": "3.12...",
  "pid": 12345,
  "host": "127.0.0.1",
  "port": 8765,
  "dispatch_mode": "dotnet_winforms_invoke",
  "queue_depth": 0,
  "work_part": null,
  "exec_count": 0,
  "uptime_seconds": 0.0
}
```

### Step 5: Run a test modeling script in your live NX session

```powershell
python -m nx_proxy run --rollback-on-error examples/cad_flange.py
```

This creates a new millimeter part in your live NX window in ~15 lines using the high-level `nx_proxy.cad` native-feature library (`Sketch`, `Extrude`, `EdgeBlend`, `HolePackage` counterbored & simple holes with lead-in chamfers, and `Chamfer`), frames it Isometric, and prints the bounding box and feature count. You can immediately orbit and inspect the part in NX.

More concise examples included:
- [examples/cad_flange.py](examples/cad_flange.py) — flange with counterbores, keyway, fillets, and chamfer
- [examples/cad_enclosure.py](examples/cad_enclosure.py) — shelled box with countersunk mounting tabs and ventilation slots
- [examples/cad_pulley.py](examples/cad_pulley.py) — revolved stepped hub/pulley with bolt circle

---

## Everyday CLI Commands

All commands work with either `python -m nx_proxy <cmd>` or `nx-proxy <cmd>` (if installed with `pip install -e .`). Add `--json` before the subcommand for machine-readable JSON output.

| Command | What it does |
| --- | --- |
| `python -m nx_proxy status` | Verify bridge connection, NX version, PID, and active work part |
| `python -m nx_proxy api` | Print the compact `cad.*` quick-reference cheat sheet (ideal for local LLMs) |
| `python -m nx_proxy session` | List open parts, active work/display part, application, and UI lock status |
| `python -m nx_proxy part --detail full` | Inspect bodies, features, sketches, expressions, and assembly components |
| `python -m nx_proxy inspect-body` | Print a body's bounding box, planar faces, and circular/vertical edges |
| `python -m nx_proxy run script.py` | Execute a `.py` NXOpen script file inside the live NX session |
| `python -m nx_proxy run --rollback-on-error script.py` | Same as above, but automatically rolls back NX changes if the script raises |
| `python -m nx_proxy run script.py -- --arg1 val` | Pass CLI arguments (`sys.argv`) to the script |
| `Get-Content script.py -Raw \| python -m nx_proxy run -` | Execute a script piped via stdin |
| `python -m nx_proxy exec "len(list(workPart.Bodies))"` | Execute inline Python NXOpen code (auto-returns last expression) |
| `python -m nx_proxy eval "workPart.Leaf"` | Evaluate a single Python expression (no undo mark) |
| `python -m nx_proxy introspect NXOpen.Features.HolePackageBuilder` | Inspect live NXOpen classes, methods, properties, and docstrings |
| `python -m nx_proxy screenshot --out viewport.png` | Export the live NX 3D viewport as a PNG image |
| `python -m nx_proxy undo` | Undo the last `nx-proxy` command in NX (`--steps N` for multiple) |
| `python -m nx_proxy reset` | Clear the persistent `exec` REPL namespace |
| `python -m nx_proxy shutdown` | Stop the in-NX bridge cleanly |
| `python -m nx_proxy build-host` | Rebuild (and re-sign) `NXProxyHost.dll` after upgrading NX |
| `python -m nx_proxy uninstall` | Remove `nx-proxy` from your Windows user NX startup environment |

---

## Using With Local / Coding AI Agents (Qwen, Claude Code, Codex, etc.)

See **[AGENTS.md](AGENTS.md)** for concise, unambiguous instructions you can point your local agent at directly. Key rules for agents:

1. Always verify connectivity first with `python -m nx_proxy status`.
2. Write complete `.py` NXOpen scripts to disk and execute them with `python -m nx_proxy run --rollback-on-error path/to/script.py`.
3. Never guess NXOpen builder property or enum names—query the live NX runtime with `python -m nx_proxy introspect <Symbol>` or a short `python -m nx_proxy exec` probe.
4. Verify geometry using `python -m nx_proxy part` (and `python -m nx_proxy screenshot --out check.png` if using a vision-capable model).

---

## Pre-bound Convenience Variables

Inside `exec` / `eval` / `run`, these handles are refreshed before every call:

- `NXOpen`, `UF` (`NXOpen.UF`)
- `theSession` / `session` (`NXOpen.Session.GetSession()`)
- `theUfSession` / `uf_session` (`NXOpen.UF.UFSession.GetUFSession()`)
- `workPart` / `work_part` (`theSession.Parts.Work`)
- `displayPart` / `display_part` (`theSession.Parts.Display`)
- `theUI` / `ui` (`NXOpen.UI.GetUI()`, `None` in batch mode)

Standard NXOpen scripts with `def main(): ...` + `if __name__ == "__main__": main()` are executed once and whatever `main()` returns is serialized and printed back to the caller.

---

## Configuration (Optional Environment Variables)

| Environment Variable | Default | Description |
| --- | --- | --- |
| `NX_PROXY_HOST` | `127.0.0.1` | Host address to bind/connect (localhost only by default) |
| `NX_PROXY_PORT` | `8765` | TCP port to bind/connect |
| `NX_PROXY_TOKEN` | *(unset)* | Optional bearer token (`Authorization: Bearer <token>`) |
| `NX_PROXY_STATE_FILE` | `%LOCALAPPDATA%\nx-proxy\session.json` | Discovery metadata written by the running bridge |
| `NX_PROXY_TIMEOUT` | `60` | Default command timeout in seconds |
| `NX_PROXY_AUTO_START` | `1` | Set to `0` to prevent `NXProxyHost.dll` from auto-starting on NX launch |

---

## Troubleshooting

- **`Could not connect to nx-proxy bridge at http://127.0.0.1:8765`**:
  1. Confirm you restarted NX **after** running `python -m nx_proxy install`.
  2. Check that `nx_plugin\startup\NXProxyHost.dll` exists. If not, run `python -m nx_proxy build-host`.
  3. Open NX's syslog (`File -> Help -> Log File`) and search for `nx-proxy` or `NXProxyHost.dll`.
  4. To load `NXProxyHost.dll` into an already-open NX session without restarting: press **Ctrl+U** (`File -> Execute -> NX Open`) and select `nx_plugin\startup\NXProxyHost.dll`.
- **`NX_UI_BUSY` error**:
  You currently have an open dialog or active command inside NX (e.g., Extrude dialog open). Press **OK** or **Cancel** in NX and retry.
- **No `.NET` Author license / unsigned DLL rejected on startup**:
  - If `build-host` printed `signed=False` and your NX license does not include `dotnet_author`, you can still run in **pure-Python foreground mode** (no `.NET` license needed): in NX click **NX Proxy → Start Foreground Fallback (Python Pump)** (or press **Alt+F8** and run `nx_plugin\nx_proxy_foreground.py`), run your commands, then run `python -m nx_proxy shutdown` when ready to interact with NX again.
- **Upgrading to a newer NX version (e.g., NX 2007 → NX 2412)**:
  Make sure `UGII_BASE_DIR` points to the new NX version and run `python -m nx_proxy build-host`, then restart NX.

---

## HTTP API Reference

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Bridge health, NX version, work part, PID, dispatch mode |
| `GET` | `/session` | Open parts, work/display part, application, UI lock status |
| `GET` | `/part` | Work part (or `?name=...&detail=full`) bodies, features, sketches, expressions, components |
| `POST` | `/exec` | Execute Python code (`code`, `mode`, `isolated`, `undo_mark`, `rollback_on_error`, `lock_ui`) |
| `POST` | `/exec-file` | Execute a `.py` file on disk (`path`, `args`, `call_main`, `undo_mark`, `rollback_on_error`) |
| `POST` | `/introspect` | Inspect a live `NXOpen` / `NXOpen.UF` symbol (`symbol`, `include_private`) |
| `POST` | `/screenshot` | Export NX viewport (`output_path`, `format`, `background`, `include_base64`) |
| `POST` | `/undo` | Undo tracked mark(s) (`steps`, `mark_id`) |
| `POST` | `/reset` | Clear persistent execution namespace |
| `POST` | `/shutdown` | Gracefully stop the bridge |

---

## Running Tests

```powershell
# Unit tests (no NX required)
python -m unittest discover -s tests -p "test_proxy.py" -v

# Live end-to-end integration test against installed Siemens NX (via run_journal.exe)
python -m unittest discover -s tests -p "test_live_nx.py" -v
```
