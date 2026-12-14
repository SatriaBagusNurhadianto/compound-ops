"""Fixed PowerShell entry point for local Windows and Windows OpenSSH.

Only the fixed bootstrap goes through the default SSH shell. The script,
working directory and environment travel separately as ASCII JSON on stdin.
"""
from __future__ import annotations

import base64
import json

_BOOTSTRAP = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
try {
    $request = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
    if ($request.cwd) { Set-Location -LiteralPath $request.cwd }
    foreach ($item in $request.env.PSObject.Properties) {
        [Environment]::SetEnvironmentVariable($item.Name, $item.Value, 'Process')
    }
    $global:LASTEXITCODE = 0
    & ([scriptblock]::Create($request.command))
    $ok = $?
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    if (-not $ok) { exit 1 }
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
"""
_ENCODED = base64.b64encode(_BOOTSTRAP.encode("utf-16-le")).decode("ascii")


def powershell_argv() -> list[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", _ENCODED]


def powershell_input(command: str, cwd: str | None, env: dict[str, str] | None) -> str:
    return json.dumps({"command": command, "cwd": cwd, "env": env or {}})
