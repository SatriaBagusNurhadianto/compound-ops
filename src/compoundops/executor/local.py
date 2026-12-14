"""LocalExecutor: run commands on this machine via sh or Windows PowerShell."""

from __future__ import annotations

import os
import sys

from compoundops.executor._proc import run_process
from compoundops.executor.powershell import powershell_argv, powershell_input
from compoundops.models.execution import CommandResult


class LocalExecutor:
    host = "local"

    def __init__(self, base_env: dict[str, str] | None = None,
                 workdir: str | None = None) -> None:
        self.base_env = base_env
        # Default cwd for commands run without an explicit one:
        # the factory injects the manifest project root for local envs,
        # mirroring SSHExecutor's spec.workdir default.
        self.workdir = workdir

    def run(
        self,
        command: str,
        *,
        timeout: int = 300,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        windows = sys.platform == "win32"
        argv = powershell_argv() if windows else ["sh", "-c", command]
        full_env = (
            {**os.environ, **(self.base_env or {}), **(env or {})}
            if (env or self.base_env)
            else None
        )
        # PowerShell 5.1 may treat brackets in the startup cwd as a
        # wildcard and silently change directories. Set it literally too.
        workdir = cwd or self.workdir
        request = powershell_input(command, os.path.abspath(workdir or "."), None) if windows else None
        return run_process(
            argv, command=command, host=self.host, timeout=timeout,
            cwd=workdir, env=full_env, stdin=request,
        )
