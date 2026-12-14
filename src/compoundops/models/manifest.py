"""Manifest domain model (docs/architecture.md section 5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import sys


@dataclass
class ProjectSpec:
    name: str
    description: str | None = None
    version_command: str | None = None
    team: str | None = None  # org experience library scope


@dataclass
class HostSpec:
    """A named SSH target within an environment. bastion/connect_timeout/
    retries/multiplex are None when undeclared — resolved against the
    environment level in the executor factory."""

    host: str
    user: str | None = None
    port: int = 22
    workdir: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    bastion: str | None = None
    connect_timeout: int | None = None
    retries: int | None = None
    multiplex: bool | None = None
    password_env: str | None = None  # operator env var holding the password
    platform: str | None = None


@dataclass
class EnvironmentSpec:
    name: str
    type: str  # "local" | "ssh"
    protected: bool = False
    host: str | None = None
    user: str | None = None
    port: int = 22
    workdir: str | None = None
    hosts: dict[str, HostSpec] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    bastion: str | None = None
    connect_timeout: int | None = None
    retries: int | None = None
    multiplex: bool | None = None
    password_env: str | None = None  # operator env var holding the password
    two_person_approval: bool = False
    platform: str | None = None


def target_platform(env: EnvironmentSpec, host_role: str | None = None) -> str:
    """Resolve the target independently of the machine running the CLI."""
    if env.type == "local":
        return "windows" if sys.platform == "win32" else "posix"
    host = env.hosts.get(host_role) if host_role else None
    return (host.platform if host else None) or env.platform or "posix"


@dataclass
class HealthSpec:
    type: str  # "http" | "process" | "port" | "command"
    url: str | None = None
    pattern: str | None = None
    port: int | None = None
    command: str | None = None


@dataclass
class LogsSpec:
    paths: list[str] = field(default_factory=list)
    command: str | None = None


@dataclass
class DiskRule:
    """One scoped disk check: warn when `df -h <path>` reaches warn_percent."""

    path: str
    warn_percent: int = 85


@dataclass
class ResourcesSpec:
    disk: list[DiskRule] = field(default_factory=list)


@dataclass
class FactSpec:
    name: str
    command: str


@dataclass
class DiagnoseSpec:
    facts: list[FactSpec] = field(default_factory=list)


@dataclass
class ServiceSpec:
    name: str
    type: str
    health: HealthSpec | None = None
    logs: LogsSpec | None = None
    host: str | None = None  # named host role from environment.hosts
    environments: list[str] | None = None  # None = every environment


@dataclass
class DependencySpec:
    name: str
    check: str | None = None


@dataclass
class ActionSpec:
    """A manifest-declared command (test / deploy / rollback)."""

    command: str
    timeout: int = 300


@dataclass
class TaskSpec:
    """A manifest-declared custom task (run via `compoundops run <name>`)."""

    command: str
    timeout: int = 300
    verify: str | None = None  # None | "health"


@dataclass
class Manifest:
    project: ProjectSpec
    environments: dict[str, EnvironmentSpec]
    services: dict[str, ServiceSpec]
    dependencies: list[DependencySpec]
    test: ActionSpec | None
    deploy: ActionSpec | None
    rollback: ActionSpec | None
    read_only_commands: list[str]
    secrets: list[str]
    path: Path
    root: Path
    tasks: dict[str, TaskSpec] = field(default_factory=dict)
    resources: ResourcesSpec | None = None
    diagnose: DiagnoseSpec | None = None


def service_scope(service: ServiceSpec, env: EnvironmentSpec) -> str | None:
    """Why `service` is out of scope for `env`, or None when it should be
    probed there. A service with `environments` runs only in the
    listed environments; a service bound to a host role runs only where that
    role is defined. Environments without a hosts table keep the legacy
    fallback to the primary target."""
    if service.environments is not None and env.name not in service.environments:
        return f"not scoped to environment '{env.name}'"
    if service.host and env.hosts and service.host not in env.hosts:
        return (f"host role '{service.host}' not present in environment "
                f"'{env.name}'")
    return None
