"""Generate read probes once for both execution and exact READ permissions."""
from __future__ import annotations

import re
import shlex


def ps_literal(value: str) -> str:
    # PowerShell also treats typographic single quotes as delimiters.
    return "'" + re.sub(r"['\u2018-\u201b]", lambda m: m[0] * 2, value) + "'"


def _windows_path(path: str) -> str:
    # In PowerShell 5.1 even -LiteralPath misresolves relative paths
    # beneath a directory containing brackets. Resolve against the PS cwd.
    return f"([IO.Path]::GetFullPath([IO.Path]::Combine((Get-Location).Path, {ps_literal(path)})))"


def disk_command(path: str, platform: str) -> str:
    if platform != "windows":
        return f"df -h {shlex.quote(path)}"
    return (
        f"$path = (Get-Item -Force -LiteralPath {_windows_path(path)}).FullName; "
        "$drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($path)); "
        "[Math]::Floor(100 * (1 - $drive.TotalFreeSpace / $drive.TotalSize))"
    )


def disk_percent(output: str, platform: str) -> int | None:
    if platform == "windows":
        value = output.strip()
        if re.fullmatch(r"[0-9]{1,3}", value) and int(value) <= 100:
            return int(value)
        return None
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    if len(lines) >= 2:
        for token in lines[-1].split():
            if token.endswith("%"):
                try:
                    return int(token[:-1])
                except ValueError:
                    return None
    return None


def log_tail(path: str, platform: str) -> str:
    if platform == "windows":
        return f"Get-Content -LiteralPath {_windows_path(path)} -Encoding UTF8 -Tail 50"
    return f"tail -n 50 {shlex.quote(path)}"


def fact_commands(platform: str) -> dict[str, tuple[str, str | None]]:
    if platform == "windows":
        return {
            "os": ("[Environment]::OSVersion.VersionString", None),
            "disk": (disk_command(".", platform), None),
            "runtime": ("python.exe --version", "py.exe --version"),
            "memory": ("$os = Get-CimInstance Win32_OperatingSystem; "
                       "'Free/total KiB: ' + $os.FreePhysicalMemory + '/' + $os.TotalVisibleMemorySize",
                       None),
        }
    return {
        "os": ("uname -a", None),
        "disk": (disk_command(".", platform), None),
        "runtime": ("python3 --version", "python --version"),
    }
