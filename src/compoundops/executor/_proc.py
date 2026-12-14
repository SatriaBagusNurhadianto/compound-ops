"""Shared subprocess mechanics for Local and SSH executors."""

from __future__ import annotations

import os
import subprocess
import time
from datetime import datetime

from compoundops.models.execution import CommandResult, ExecStatus


def run_process(
    argv: list[str],
    *,
    command: str,
    host: str,
    timeout: int,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    stdin: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> CommandResult:
    """Run argv, map outcome to CommandResult with explicit precedence.

    Precedence: error > timeout > nonzero exit (failed) > successful.
    `extra_env` (ssh password auth) REPLACES env with a copy of
    the inherited environment plus the given overrides — secrets ride env
    vars without touching argv.
    """
    started = time.monotonic()
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    run_env = env
    if extra_env is not None:
        run_env = {**os.environ, **extra_env}
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, cwd=cwd,
            env=run_env, input=stdin, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        return _finish(command, argv, host, ExecStatus.timeout, None,
                       _text(exc.stdout), _text(exc.stderr), started, started_at)
    except OSError as exc:
        return _finish(command, argv, host, ExecStatus.error, None, "", str(exc),
                       started, started_at)
    status = ExecStatus.successful if proc.returncode == 0 else ExecStatus.failed
    return _finish(command, argv, host, status, proc.returncode, proc.stdout,
                   proc.stderr, started, started_at)


def _finish(
    command: str,
    argv: list[str],
    host: str,
    status: ExecStatus,
    exit_code: int | None,
    stdout: str,
    stderr: str,
    started: float,
    started_at: str,
) -> CommandResult:
    return CommandResult(
        command=command,
        argv=argv,
        host=host,
        status=status,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        started_at=started_at,
        finished_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        duration_s=round(time.monotonic() - started, 3),
    )


def _text(data: object) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode(errors="replace")
    return str(data)
