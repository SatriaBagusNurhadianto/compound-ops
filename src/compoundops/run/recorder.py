"""RunRecorder: persist run records under .ops/runs/<run-id>/.

Layout (docs/architecture.md section 6):
    status       one machine-readable word, written at start AND finalize
    run.yaml     the structured record
    commands.log append-only, one redacted line per executed command
    summary.md   human narrative
    evidence/    recorder-written artifacts (redacted)
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path

import yaml

from compoundops.models.execution import CommandResult
from compoundops.models.run import RunStatus, RunStep
from compoundops.run.redactor import redact


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class RunLockBlocked(RuntimeError):
    """Another apply-mode run holds this checkout's run.lock (issue #7:
    one mutating run per working copy — a local mutex; per-clone .ops makes
    cross-machine locking meaningless by construction)."""


def _windows_kernel():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetLastError = ctypes.get_last_error
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel


def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        # os.kill(pid, 0) TERMINATES processes on Windows. Only request
        # SYNCHRONIZE and treat ambiguous errors as a live lock owner.
        if not 0 < pid <= 0xffffffff:
            return True
        kernel = _windows_kernel()
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            return kernel.GetLastError() != 87  # ERROR_INVALID_PARAMETER
        try:
            return kernel.WaitForSingleObject(handle, 0) != 0  # WAIT_OBJECT_0
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OverflowError:
        return True
    except ProcessLookupError:
        return False
    except OSError:  # PermissionError: exists but owned by another user
        return True
    return True


def _acquire_run_lock(root: Path, rec: "RunRecorder") -> None:
    lock = root / ".ops" / "runs" / "run.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    # Serialize check-and-replace as well as initial creation. Never unlink
    # this guard: contenders must lock the same inode. Closing releases it.
    with (lock.parent / ".run.guard").open("a+b") as guard:
        try:
            if sys.platform == "win32":
                import msvcrt
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RunLockBlocked(f"cannot acquire apply guard for {lock}: {exc}") from exc
        _claim_run_lock(lock, rec)


def _claim_run_lock(lock: Path, rec: "RunRecorder") -> None:
    payload = json.dumps({
        "run_id": rec.run_id, "pid": os.getpid(),
        "host": socket.gethostname(), "task": rec.task,
        "environment": rec.environment, "started_at": rec.started_at})
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            holder = json.loads(lock.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            holder = None
        if not isinstance(holder, dict) or type(holder.get("pid")) is not int or holder["pid"] <= 0:
            raise RunLockBlocked(f"cannot verify owner of {lock}. Check for active runs manually.")
        if holder.get("host") != socket.gethostname():
            raise RunLockBlocked(
                f"another apply run holds the lock from host "
                f"{holder.get('host')!r} (run {holder.get('run_id')}, task "
                f"{holder.get('task')}) — if that host is gone, delete "
                f"{lock} by hand and re-run")
        pid = holder["pid"]
        if _pid_alive(pid):
            raise RunLockBlocked(
                f"another apply run is in progress in this checkout "
                f"(run {holder.get('run_id')}, task {holder.get('task')}, "
                f"pid {pid}, started {holder.get('started_at')}); wait for "
                f"it or investigate `compoundops runs show "
                f"{holder.get('run_id')}`")
        print(f"note: stole stale run.lock (dead pid {pid}, task "
              f"{holder.get('task')})",
              file=sys.stderr)
        lock.write_text(payload, encoding="utf-8")
        rec._lock_owned = True
        return
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    rec._lock_owned = True


def _release_run_lock(rec: "RunRecorder") -> None:
    lock = rec.run_dir.parent / "run.lock"
    try:
        holder = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(holder, dict) and holder.get("run_id") == rec.run_id:
        try:
            lock.unlink()
        except OSError:
            pass


def _git_commit(root: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10, encoding="utf-8", errors="replace",
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


class RunRecorder:
    def __init__(
        self,
        run_dir: Path,
        *,
        project: str,
        environment: str,
        task: str,
        mode: str,
        actor: str = "unknown",
        git_commit: str | None,
        started_at: str,
        secret_values: list[str] | None = None,
        safety_baseline: str | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.run_id = run_dir.name
        self.project = project
        self.environment = environment
        self.task = task
        self.mode = mode
        self.actor = actor
        self.artifact_version: str | None = None
        self.git_commit = git_commit
        self.started_at = started_at
        self.secret_values = secret_values or []
        self.steps: list[RunStep] = []
        self.problems: list[str] = []
        self.resolution = ""
        self.recalled: list[str] = []
        self.finished_at: str | None = None
        self.status: RunStatus | None = None
        self.approvals: list[dict] = []  # structured approval-chain records
        self.safety_baseline = safety_baseline
        self._lock_owned = False

    @classmethod
    def create(
        cls,
        root: str | Path,
        *,
        project: str,
        environment: str,
        task: str,
        mode: str,
        actor: str | None = None,
        secret_values: list[str] | None = None,
    ) -> RunRecorder:
        from compoundops.safety.baseline import load_baseline
        baseline = load_baseline()  # loud on a broken file, before any dirs
        root = Path(root)
        stamp = datetime.now()
        run_id = f"run-{stamp:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        run_dir = root / ".ops" / "runs" / run_id
        rec = cls(
            run_dir,
            project=project,
            environment=environment,
            task=task,
            mode=mode,
            actor=actor or "unknown",
            git_commit=_git_commit(root),
            started_at=_now(),
            secret_values=secret_values,
            safety_baseline=baseline.version if baseline else None,
        )
        if mode == "apply":
            _acquire_run_lock(root, rec)
        (run_dir / "evidence").mkdir(parents=True, exist_ok=True)
        (run_dir / "status").write_text("running\n", encoding="utf-8")
        (run_dir / "commands.log").write_text("", encoding="utf-8")
        rec._write_run_yaml()
        return rec

    def record_approval(self, entry: dict) -> None:
        """Structured approval event: who approved which plan
        digest, when — from the approval ledger, not the executor's actor."""
        self.approvals.append(entry)
        self._write_run_yaml()

    def log_command(self, result: CommandResult) -> None:
        line = (
            f"{_now()} host={result.host} exit={result.exit_code} "
            f"status={result.status.value} cmd={self.redact(result.command)}\n"
        )
        with (self.run_dir / "commands.log").open("a", encoding="utf-8") as fh:
            fh.write(line)

    def add_evidence(self, name: str, content: str) -> Path:
        path = self.run_dir / "evidence" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.redact(content), encoding="utf-8")
        return path

    def redact_data(self, data):
        """Redact before serialization so escaping cannot hide or corrupt values."""
        if isinstance(data, dict):
            return {key: self.redact_data(value) for key, value in data.items()}
        if isinstance(data, list):
            return [self.redact_data(item) for item in data]
        return self.redact(data) if isinstance(data, str) else data

    def add_json_evidence(self, name: str, data: dict) -> Path:
        path = self.run_dir / "evidence" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.redact_data(data), indent=2), encoding="utf-8")
        return path

    def add_step(self, step: RunStep) -> None:
        self.steps.append(step)

    def set_artifact_version(self, version: str) -> None:
        self.artifact_version = version
        self._write_run_yaml()

    def finish(
        self,
        status: RunStatus,
        *,
        problems: list[str] | None = None,
        resolution: str = "",
        recalled: list[str] | None = None,
    ) -> None:
        self.status = status
        self.problems = problems or []
        self.resolution = resolution
        self.recalled = recalled or []
        self.finished_at = _now()
        (self.run_dir / "status").write_text(status.value + "\n", encoding="utf-8")
        self._write_run_yaml()
        (self.run_dir / "summary.md").write_text(self._summary_md(), encoding="utf-8")
        if self._lock_owned:
            _release_run_lock(self)

    def redact(self, text: str) -> str:
        return redact(text, extra_secret_values=self.secret_values)

    def _write_run_yaml(self) -> None:
        data = {
            "id": self.run_id,
            "project": self.project,
            "environment": self.environment,
            "task": self.task,
            "mode": self.mode,
            "actor": self.actor,
            "safety_baseline": self.safety_baseline,
            "artifact_version": self.artifact_version,
            "git_commit": self.git_commit,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status.value if self.status else "running",
            "steps": [s.to_dict() for s in self.steps],
            "approvals": self.approvals,
            "recalled_experiences": self.recalled,
            "problems": self.problems,
            "resolution": self.resolution,
            "artifacts": sorted(
                p.name for p in (self.run_dir / "evidence").glob("*") if p.is_file()
            ),
        }
        (self.run_dir / "run.yaml").write_text(
            yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )

    def _summary_md(self) -> str:
        status = self.status.value if self.status else "running"
        lines = [
            f"# Run {self.run_id}",
            "",
            f"- **project**: {self.project}",
            f"- **environment**: {self.environment}",
            f"- **task**: {self.task}",
            f"- **mode**: {self.mode}",
            f"- **actor**: {self.actor}",
            f"- **status**: {status}",
            f"- **git commit**: {self.git_commit or 'n/a'}",
            "",
            "## Steps",
        ]
        for step in self.steps:
            lines.append(f"- **{step.name}**: {step.status} — {step.detail}")
        lines += ["", "## Recalled experiences"]
        lines += [f"- {exp}" for exp in self.recalled] or ["- none"]
        lines += ["", "## Problems encountered"]
        lines += [f"- {p}" for p in self.problems] or ["- none"]
        lines += ["", "## Resolution", self.resolution or "n/a", ""]
        artifacts = sorted(
            p.name for p in (self.run_dir / "evidence").glob("*") if p.is_file()
        )
        lines += ["## Evidence artifacts"]
        lines += [f"- evidence/{name}" for name in artifacts] or ["- none"]
        lines.append("")
        return "\n".join(lines)
