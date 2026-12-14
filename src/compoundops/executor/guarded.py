"""GuardedExecutor: enforces the READ-mode command classification in code.

Wraps any Executor. In READ mode, commands must either be classified
read-only (docs/security-model.md section 3) or be one of the manifest's
trusted read probes (dependency checks / health probes / declared log tails),
assembled by core code — never taken verbatim from the manifest as arbitrary
commands.
"""

from __future__ import annotations

from datetime import datetime
from fnmatch import fnmatchcase

from compoundops.executor.classify import classify_readonly
from compoundops.models.execution import CommandResult, ExecStatus
from compoundops.safety.policy import SafetyMode


class GuardedExecutor:
    def __init__(
        self,
        inner: object,
        mode: SafetyMode,
        extra_allowed: list[str] | None = None,
        trusted_commands: set[str] | None = None,
        deny_patterns: list[str] | None = None,
        platform: str = "posix",
    ) -> None:
        self.platform = platform
        self.inner = inner
        self.mode = mode
        self.extra_allowed = extra_allowed or []
        self.trusted_commands = trusted_commands or set()
        # org safety baseline: glob over the full command line,
        # checked BEFORE mode logic — denied in apply too, and no manifest
        # field can reach this list
        self.deny_patterns = deny_patterns or []

    def run(
        self,
        command: str,
        *,
        timeout: int = 300,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        for pattern in self.deny_patterns:
            denied = (fnmatchcase(command.casefold(), pattern.casefold())
                      if self.platform == "windows" else fnmatchcase(command, pattern))
            if denied:
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                return CommandResult(
                    command=command,
                    argv=None,
                    host=getattr(self.inner, "host", "guarded"),
                    status=ExecStatus.error,
                    exit_code=None,
                    stdout="",
                    stderr=(f"denied by org safety baseline: rule "
                            f"'{pattern}' (enforced in every mode; "
                            f"manifests cannot waive it)"),
                    started_at=now,
                    finished_at=now,
                    duration_s=0.0,
                )
        if self.mode is SafetyMode.read and command not in self.trusted_commands:
            if self.platform == "windows":
                ok = command in self.extra_allowed
                reason = "Windows requires an exact trusted read command"
            else:
                ok, reason = classify_readonly(command, self.extra_allowed)
            if not ok:
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                return CommandResult(
                    command=command,
                    argv=None,
                    host=getattr(self.inner, "host", "guarded"),
                    status=ExecStatus.error,
                    exit_code=None,
                    stdout="",
                    stderr=f"blocked by READ-mode safety: {reason}",
                    started_at=now,
                    finished_at=now,
                    duration_s=0.0,
                )
        return self.inner.run(command, timeout=timeout, cwd=cwd, env=env)
