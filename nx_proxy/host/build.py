"""Build NXProxyHost.dll against the installed Siemens NX managed assemblies.

Supports both:
  - NX 1926 – NX 2312 (.NET Framework 4.x via built-in Windows csc.exe)
  - NX 2406 / NX 2412+ (.NET 6/8 via `dotnet build`, auto-detected)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Optional


def _find_ugii_base_dir(override: Optional[str] = None) -> Path:
    base = override or os.environ.get("UGII_BASE_DIR")
    if not base:
        raise RuntimeError(
            "UGII_BASE_DIR is not set. Set UGII_BASE_DIR to your Siemens NX installation folder "
            "(e.g. C:\\Program Files\\Siemens\\NX2007 or C:\\Program Files\\Siemens\\NX2412)."
        )
    p = Path(base)
    if not p.is_dir():
        raise RuntimeError("UGII_BASE_DIR does not exist: {}".format(p))
    return p


def _find_csc_exe() -> Optional[Path]:
    candidates = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe",
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe",
    ]
    for c in candidates:
        if c.is_file():
            return c
    which = shutil.which("csc")
    return Path(which) if which else None


def _nxopen_uses_dotnet_core(managed_dir: Path) -> bool:
    """Detect whether NX's managed NXOpen.dll targets modern .NET (NX 2406/2412+)."""
    if (managed_dir / "NXOpen.deps.json").exists() or (managed_dir / "NXOpen.runtimeconfig.json").exists():
        return True
    nxopen_dll = managed_dir / "NXOpen.dll"
    if nxopen_dll.is_file():
        try:
            raw = nxopen_dll.read_bytes()
            if b".NETCoreApp,Version=v" in raw:
                return True
        except Exception:
            pass
    return False


def _detect_dotnet_tfm(managed_dir: Path) -> str:
    """Detect target framework moniker (e.g. net8.0-windows) from NXOpen.dll metadata."""
    nxopen_dll = managed_dir / "NXOpen.dll"
    if nxopen_dll.is_file():
        try:
            raw = nxopen_dll.read_bytes()
            for ver in ("10.0", "9.0", "8.0", "6.0"):
                if (".NETCoreApp,Version=v" + ver).encode("ascii") in raw:
                    return "net{}-windows".format(ver)
        except Exception:
            pass
    return "net8.0-windows"


def build_host_dll(
    ugii_base_dir: Optional[str] = None,
    output_path: Optional[Path] = None,
    sign: bool = False,
) -> Dict[str, str]:
    """Compile NXProxyHost.cs into NXProxyHost.dll targeting the installed NX version."""
    repo_root = Path(__file__).resolve().parent.parent.parent
    src_cs = repo_root / "nx_proxy" / "host" / "NXProxyHost.cs"
    out_dll = Path(output_path) if output_path else (repo_root / "nx_plugin" / "startup" / "NXProxyHost.dll")
    out_dll.parent.mkdir(parents=True, exist_ok=True)

    nx_base = _find_ugii_base_dir(ugii_base_dir)
    managed_dir = nx_base / "NXBIN" / "managed"
    nxopen_dll = managed_dir / "NXOpen.dll"
    nxutil_dll = managed_dir / "NXOpen.Utilities.dll"

    if not nxopen_dll.is_file():
        raise RuntimeError("NXOpen.dll not found at {}".format(nxopen_dll))

    sign_res = nx_base / "UGOPEN" / "NXSigningResource.res"
    res_arg = sign_res if sign_res.is_file() else None

    if _nxopen_uses_dotnet_core(managed_dir):
        tfm = _detect_dotnet_tfm(managed_dir)
        compiler = _build_with_dotnet_sdk(src_cs, out_dll, nxopen_dll, nxutil_dll, res_arg, tfm=tfm)
    else:
        compiler = _build_with_csc(src_cs, out_dll, nxopen_dll, nxutil_dll, res_arg)

    signed = False
    sign_note = ""
    if sign and res_arg is not None:
        sign_exe = nx_base / "NXBIN" / "SignDotNet.exe"
        if sign_exe.is_file():
            res = subprocess.run([str(sign_exe), str(out_dll)], capture_output=True, text=True, check=False)
            signed = res.returncode == 0
            if not signed:
                sign_note = (res.stdout + "\n" + res.stderr).strip()[:300]

    result: Dict[str, object] = {
        "ok": True,
        "dll": str(out_dll),
        "compiler": compiler,
        "ugii_base_dir": str(nx_base),
        "signed": signed,
    }
    if sign_note:
        result["sign_note"] = sign_note
    return result


def _build_with_csc(
    src_cs: Path,
    out_dll: Path,
    nxopen_dll: Path,
    nxutil_dll: Path,
    sign_res: Optional[Path] = None,
) -> str:
    csc = _find_csc_exe()
    if csc is None:
        raise RuntimeError("Could not find csc.exe (.NET Framework compiler) on this machine.")

    cmd = [
        str(csc),
        "/nologo",
        "/target:library",
        "/platform:x64",
        "/optimize+",
        "/out:{}".format(out_dll),
        "/r:{}".format(nxopen_dll),
        "/r:{}".format(nxutil_dll),
        "/r:System.dll",
        "/r:System.Windows.Forms.dll",
    ]
    if sign_res is not None:
        cmd.append("/resource:{}".format(sign_res))
    cmd.append(str(src_cs))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            "csc.exe failed (exit {}):\n{}\n{}".format(proc.returncode, proc.stdout, proc.stderr)
        )
    return str(csc)


def _build_with_dotnet_sdk(
    src_cs: Path,
    out_dll: Path,
    nxopen_dll: Path,
    nxutil_dll: Path,
    sign_res: Optional[Path] = None,
    tfm: str = "net8.0-windows",
) -> str:
    dotnet = shutil.which("dotnet")
    if not dotnet:
        raise RuntimeError("NX targets modern .NET ({}) but `dotnet` SDK was not found on PATH.".format(tfm))

    res_xml = (
        "    <EmbeddedResource Include=\"{}\" LogicalName=\"NXSigningResource.res\" />\n".format(sign_res)
        if sign_res is not None
        else ""
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        csproj = tmp_dir / "NXProxyHost.csproj"
        csproj.write_text(
            "<Project Sdk=\"Microsoft.NET.Sdk\">\n"
            "  <PropertyGroup>\n"
            "    <TargetFramework>{tfm}</TargetFramework>\n"
            "    <UseWindowsForms>true</UseWindowsForms>\n"
            "    <PlatformTarget>x64</PlatformTarget>\n"
            "    <EnableDefaultCompileItems>false</EnableDefaultCompileItems>\n"
            "    <AssemblyName>NXProxyHost</AssemblyName>\n"
            "    <CopyLocalLockFileAssemblies>false</CopyLocalLockFileAssemblies>\n"
            "  </PropertyGroup>\n"
            "  <ItemGroup>\n"
            "    <Compile Include=\"{src}\" />\n"
            "{res}"
            "    <Reference Include=\"NXOpen\"><HintPath>{nxopen}</HintPath><Private>false</Private></Reference>\n"
            "    <Reference Include=\"NXOpen.Utilities\"><HintPath>{nxutil}</HintPath><Private>false</Private></Reference>\n"
            "  </ItemGroup>\n"
            "</Project>\n".format(tfm=tfm, src=src_cs, res=res_xml, nxopen=nxopen_dll, nxutil=nxutil_dll),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [dotnet, "build", str(csproj), "-c", "Release", "-o", str(tmp_dir / "out")],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                "dotnet build failed (exit {}):\n{}\n{}".format(proc.returncode, proc.stdout, proc.stderr)
            )
        built = tmp_dir / "out" / "NXProxyHost.dll"
        if not built.is_file():
            raise RuntimeError("dotnet build succeeded but NXProxyHost.dll was not produced.")
        shutil.copy2(built, out_dll)
    return dotnet


if __name__ == "__main__":
    import json

    print(json.dumps(build_host_dll(sign=True), indent=2))
