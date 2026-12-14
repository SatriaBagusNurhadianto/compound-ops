"""Executor factory: build the right executor for a manifest environment.

V0.1: LocalExecutor for `local`, SSHExecutor for `ssh`. Future executors
(AnsibleRunner / Docker / Kubernetes) plug in here — the Protocol is the
only contract workflows see. Also builds the manifest's trusted read-probe
command set for GuardedExecutor.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from compoundops.executor.base import Executor
from compoundops.executor.guarded import GuardedExecutor
from compoundops.executor.local import LocalExecutor
from compoundops.executor.logging import LoggingExecutor
from compoundops.executor.ssh import SSHExecutor
from compoundops.health.checker import health_command
from compoundops.models.manifest import EnvironmentSpec, HostSpec, Manifest, target_platform
from compoundops.run.recorder import RunRecorder
from compoundops.safety.baseline import load_baseline
from compoundops.safety.policy import SafetyMode


def resolve_host_spec(env: EnvironmentSpec, host_role: str | None = None) -> HostSpec:
    """Resolve the HostSpec for an environment, optionally via a named role."""
    if host_role and host_role in env.hosts:
        return env.hosts[host_role]
    return HostSpec(host=env.host or "", user=env.user, port=env.port,
                    workdir=env.workdir)


def resolve_ssh_knobs(env: EnvironmentSpec, spec: HostSpec) -> HostSpec:
    """Fill undeclared SSH hardening knobs with env-level values,
    then defaults: connect_timeout 10s, retries 0, multiplex on. Mutates and
    returns the spec; the env primary inherits env-level declarations, and
    role specs inherit unless they declare their own."""
    for attr, default in (("bastion", None), ("connect_timeout", 10),
                          ("retries", 0), ("multiplex", True),
                          ("password_env", None)):
        value = getattr(spec, attr, None)
        if value is None:
            value = getattr(env, attr, None)
        if value is None:
            value = default
        setattr(spec, attr, value)
    return spec


_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_refs(mapping: dict[str, str], operator_env: dict[str, str]) -> dict[str, str]:
    """Replace ${VAR} references from the operator environment (missing -> gone).

    The manifest stores references, never secret values (security-model §5).
    """
    def sub(value: str) -> str:
        return _ENV_REF.sub(lambda m: operator_env.get(m.group(1), ""), value)
    return {k: sub(v) for k, v in mapping.items()}


def make_executor(env: EnvironmentSpec, host_role: str | None = None,
                  *, project_root: Path | None = None) -> Executor:
    """project_root: the local executor's default workdir —
    local probes resolve relative paths against the project root, same
    as actions (ctx.action_cwd). Ignored for ssh (spec.workdir applies)."""
    base_env = dict(env.env)
    if host_role and host_role in env.hosts and env.hosts[host_role].env:
        base_env.update(env.hosts[host_role].env)
    base_env = _expand_env_refs(base_env, dict(os.environ))
    if env.type == "local":
        return LocalExecutor(base_env=base_env or None,
                             workdir=str(project_root) if project_root else None)
    spec = resolve_ssh_knobs(env, resolve_host_spec(env, host_role))
    spec.platform = target_platform(env, host_role)
    return SSHExecutor(spec, base_env=base_env or None)


# Core-generated fact probes: exact strings, read-only by construction,
# trusted so READ-mode classification never blocks environment inspection.
CORE_FACTS_COMMANDS = {
    "uname -a",
    "df -h .",
    "free -m",
    "vm_stat",
    "python3 --version",
    "python --version",
}


def build_trusted_commands(manifest: Manifest) -> set[str]:
    """Commands trusted in READ mode: core fact probes plus the manifest's
    read probes (dependency checks, health probes, declared log tails).
    Assembled by core code from read-designated fields only."""
    trusted: set[str] = set(CORE_FACTS_COMMANDS)
    for dep in manifest.dependencies:
        if dep.check:
            trusted.add(dep.check)
    for service in manifest.services.values():
        cmd = health_command(service)
        if cmd:
            trusted.add(cmd)
        if service.logs:
            for path in service.logs.paths:
                trusted.add(f"tail -n 50 {path}")
    return trusted


def _wrap_run_executor(
    env: EnvironmentSpec, host_role: str | None,
    manifest: Manifest, mode: SafetyMode, recorder: RunRecorder,
) -> Executor:
    baseline = load_baseline()  # org-wide, projects can't loosen
    trusted = build_trusted_commands(manifest)
    if target_platform(env, host_role) == "windows":
        # POSIX probes and aliases have different semantics in PowerShell.
        trusted = {dep.check for dep in manifest.dependencies if dep.check}
        trusted.update(svc.health.command for svc in manifest.services.values()
                       if svc.health and svc.health.type == "command" and svc.health.command)
    if baseline is not None:
        trusted |= set(baseline.read_only_extra)
    return GuardedExecutor(
        LoggingExecutor(
            make_executor(env, host_role, project_root=manifest.root),
            recorder),
        mode,
        extra_allowed=manifest.read_only_commands,
        platform=target_platform(env, host_role),
        trusted_commands=trusted,
        deny_patterns=baseline.deny if baseline else None,
    )


def make_run_executor(
    manifest: Manifest, env_name: str, mode: SafetyMode, recorder: RunRecorder
) -> Executor:
    """The full stack workflows get: guarded + logging over the env executor."""
    env = manifest.environments[env_name]
    return _wrap_run_executor(env, None, manifest, mode, recorder)


def make_role_run_executors(
    manifest: Manifest, env_name: str, mode: SafetyMode, recorder: RunRecorder
) -> dict[str | None, Executor]:
    """One fully-wrapped executor per declared host role plus the default
    target (None key) — multi-host routing. SSH executors are
    thin argv builders, so eagerly building every role costs nothing; one
    recorder keeps a single commands.log and CommandResult.host labels
    which target ran each command."""
    env = manifest.environments[env_name]
    out: dict[str | None, Executor] = {
        None: _wrap_run_executor(env, None, manifest, mode, recorder)}
    for role in env.hosts:
        out[role] = _wrap_run_executor(env, role, manifest, mode, recorder)
    return out
