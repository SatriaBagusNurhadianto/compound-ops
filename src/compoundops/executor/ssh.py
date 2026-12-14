"""SSHExecutor: run commands on a remote host via the system ssh binary.

Deliberately thin: no paramiko, no config management. Keys come from
ssh-agent / ~/.ssh/config; the manifest carries host/user/port only
(docs/security-model.md section 5). Password-only hosts declare
password_env: the password is read from the operator
environment and passed to ssh through a secret-free askpass helper —
BatchMode is lifted only for those hosts. Runs as the remote user with
exactly that user's privileges.
"""

from __future__ import annotations

import os
import shlex
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from compoundops.executor._proc import run_process
from compoundops.executor.powershell import powershell_argv, powershell_input
from compoundops.models.execution import CommandResult, ExecStatus
from compoundops.models.manifest import HostSpec


def build_argv(
    spec: HostSpec,
    command: str,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    base_env: dict[str, str] | None = None,
    control_path: str | None = None,
) -> list[str]:
    """Build the ssh argv for a remote command, including cd/env wrapping.

    An explicit `cwd` wins; otherwise the spec's workdir (from the manifest
    environment) applies. `base_env` (manifest-level declarations) is merged
    under the per-call `env`. Hardening knobs: bastion -J,
    spec-driven ConnectTimeout, ServerAlive keepalives, and — only when
    both the spec asks for multiplexing AND a usable control_path is given
    — ControlMaster reuse options. Pure function: no control_path, no
    multiplex options (argv identical to pre-v0.9.0).
    """
    if spec.platform == "windows":
        remote = " ".join(powershell_argv())
    else:
        merged = {**(base_env or {}), **(env or {})}
        remote = command
        if merged:
            exports = " ".join(f"{k}={shlex.quote(v)}" for k, v in merged.items())
            remote = f"export {exports}; {remote}"
        effective_cwd = cwd or spec.workdir
        if effective_cwd:
            # Guard the entire command, including statements after semicolons.
            remote = f"cd {shlex.quote(effective_cwd)} || exit $?; {remote}"
    target = f"{spec.user}@{spec.host}" if spec.user else spec.host
    argv = ["ssh"]
    if not spec.password_env:
        argv += ["-o", "BatchMode=yes"]
    argv += ["-o", f"ConnectTimeout={spec.connect_timeout or 10}",
             "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
    if spec.bastion:
        argv += ["-J", spec.bastion]
    if spec.multiplex and control_path:
        argv += ["-o", "ControlMaster=auto",
                 "-o", f"ControlPath={control_path}",
                 "-o", "ControlPersist=10m"]
    if spec.port and spec.port != 22:
        argv += ["-p", str(spec.port)]
    argv.append(target)
    argv.append(remote)
    return argv


def _prepare_control_dir() -> Path | None:
    """0700 dir for ControlMaster sockets; None (reuse disabled) when it
    cannot be created — degrade, never fail a run over plumbing."""
    override = os.environ.get("COMPOUNDOPS_SSH_DIR")
    root = Path(override) if override else Path.home() / ".compoundops" / "ssh"
    try:
        root.mkdir(parents=True, exist_ok=True)
        os.chmod(root, 0o700)
    except OSError:
        return None
    return root


_ASKPASS_BODY = '#!/bin/sh\nprintf \'%s\\n\' "$COMPOUNDOPS_SSH_PASSWORD"\n'


def _prepare_askpass() -> Path | None:
    """0700 askpass helper for password auth. The script holds
    NO secret: it prints the subprocess-only COMPOUNDOPS_SSH_PASSWORD env
    var. None when the dir cannot be created — degrade, never fail a run
    over plumbing (ssh then fails fast with no tty/askpass, exit 255)."""
    root = _prepare_control_dir()
    if root is None:
        return None
    path = root / "askpass.sh"
    try:
        if not path.exists() or path.read_text() != _ASKPASS_BODY:
            path.write_text(_ASKPASS_BODY)
        os.chmod(path, 0o700)
    except OSError:
        return None
    return path


def _config_error_result(argv: list[str], command: str, host: str,
                         stderr: str) -> CommandResult:
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    return CommandResult(command=command, argv=argv, host=host,
                         status=ExecStatus.error, exit_code=None,
                         stdout="", stderr=stderr,
                         started_at=now, finished_at=now, duration_s=0.0)


class SSHExecutor:
    def __init__(self, spec: HostSpec, base_env: dict[str, str] | None = None) -> None:
        self.spec = spec
        self.base_env = base_env
        self.host = f"{spec.user}@{spec.host}" if spec.user else spec.host
        control_dir = _prepare_control_dir() if spec.multiplex and sys.platform != "win32" else None
        self.control_path = str(control_dir / "cm-%C") if control_dir else None
        self.askpass_path = _prepare_askpass() if spec.password_env and sys.platform != "win32" else None

    def run(
        self,
        command: str,
        *,
        timeout: int = 300,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        """One attempt per connection-level failure, up to spec.retries.
        A nonzero-exit command is NEVER retried (rerunning a half-done
        action script is the hazard); ssh exit 255 counts as connection
        level, not command failure (ansible UNREACHABLE convention)."""
        argv = build_argv(self.spec, command, cwd=cwd, env=env,
                          base_env=self.base_env,
                          control_path=self.control_path)
        extra_env = None
        if self.spec.password_env:
            if sys.platform == "win32":
                return _config_error_result(
                    argv, command, self.host,
                    "password_env is unsupported on Windows operators. Use SSH key authentication.")
            password = os.environ.get(self.spec.password_env)
            if not password:
                return _config_error_result(
                    argv, command, self.host,
                    f"password env {self.spec.password_env} is not set — export "
                    f"it in the operator shell (the name must also be listed "
                    f"under manifest secrets), then rerun; no ssh attempt was made")
            if self.askpass_path:
                extra_env = {
                    "SSH_ASKPASS": str(self.askpass_path),
                    "SSH_ASKPASS_REQUIRE": "force",
                    "DISPLAY": os.environ.get("DISPLAY") or ":0",
                    "COMPOUNDOPS_SSH_PASSWORD": password,
                }
        inputs = {}
        if self.spec.platform == "windows":
            inputs["stdin"] = powershell_input(
                command, cwd or self.spec.workdir, {**(self.base_env or {}), **(env or {})})
        attempts = 1 + max(0, self.spec.retries or 0)
        for attempt in range(attempts):
            if attempt:
                time.sleep(0.3 * attempt)
            result = run_process(argv, command=command, host=self.host,
                                 timeout=timeout, extra_env=extra_env, **inputs)
            # Windows OpenSSH also reports connection errors as unsigned -1.
            if result.status is ExecStatus.failed and (
                result.exit_code == 255 or
                (sys.platform == "win32" and result.exit_code == 0xffffffff)
            ):
                result = replace(
                    result, status=ExecStatus.error,
                    stderr=result.stderr
                    + f"\n(ssh connection-level failure, exit {result.exit_code})")
            if result.status is not ExecStatus.error:
                break
        return result
