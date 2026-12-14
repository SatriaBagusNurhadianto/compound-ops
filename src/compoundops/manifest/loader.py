"""Load and validate .ops/project-ops.yaml manifests."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from compoundops.models.manifest import (
    ActionSpec,
    DependencySpec,
    DiagnoseSpec,
    DiskRule,
    EnvironmentSpec,
    FactSpec,
    HealthSpec,
    HostSpec,
    LogsSpec,
    Manifest,
    ProjectSpec,
    ResourcesSpec,
    ServiceSpec,
    TaskSpec,
    target_platform,
)


class ManifestError(Exception):
    """Raised when a manifest is missing, unparseable, or invalid."""


ENV_TYPES = {"local", "ssh"}
HEALTH_TYPES = {"http", "process", "port", "command"}
HEALTH_REQUIRED_FIELDS = {"http": "url", "process": "pattern", "port": "port", "command": "command"}
TOP_LEVEL_FIELDS = {
    "project",
    "environments",
    "services",
    "dependencies",
    "test",
    "deploy",
    "rollback",
    "read_only_commands",
    "secrets",
    "resources",
    "diagnose",
    "tasks",
}
PROTECTED_NAMES = {"prod", "production"}
RESERVED_TASK_NAMES = frozenset({
    "inspect", "test", "verify", "health", "deploy", "rollback", "diagnose",
    "recall", "learn", "init", "experience", "feedback", "validate",
    "skill-install", "run",
})


def load_manifest(project_dir: str | Path) -> Manifest:
    """Load <project_dir>/.ops/project-ops.yaml."""
    root = Path(project_dir)
    path = root / ".ops" / "project-ops.yaml"
    if not path.is_file():
        raise ManifestError(
            f"no .ops/project-ops.yaml under {root} — run `compoundops init` to scaffold one"
        )
    return load_manifest_file(path)


def load_manifest_file(path: str | Path) -> Manifest:
    path = Path(path)
    root = path.parent.parent  # .ops/project-ops.yaml -> project root
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ManifestError(f"cannot parse {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"cannot parse {path}: manifest must be a YAML mapping")

    errors: list[str] = []
    for key in data:
        if key not in TOP_LEVEL_FIELDS:
            errors.append(f"unknown top-level field '{key}' (allowed: {sorted(TOP_LEVEL_FIELDS)})")

    project = _parse_project(data.get("project"), errors)
    environments = _parse_environments(data.get("environments"), errors)
    services = _parse_services(data.get("services"), environments, errors)
    dependencies = _parse_dependencies(data.get("dependencies"), errors)
    test = _parse_action("test", data.get("test"), errors)
    deploy = _parse_action("deploy", data.get("deploy"), errors)
    rollback = _parse_action("rollback", data.get("rollback"), errors)
    read_only_commands = _parse_str_list("read_only_commands", data.get("read_only_commands"), errors)
    secrets = _parse_str_list("secrets", data.get("secrets"), errors)
    resources = _parse_resources(data.get("resources"), errors)
    diagnose = _parse_diagnose(data.get("diagnose"), errors)
    tasks = _parse_tasks(data.get("tasks"), errors)

    for env in environments.values():
        declared = [(f"environments.{env.name}", env.password_env)]
        declared += [(f"environments.{env.name}.hosts.{role}", h.password_env)
                     for role, h in env.hosts.items()]
        for label, var in declared:
            if var and var not in secrets:
                errors.append(
                    f"{label}.password_env: '{var}' must also be listed under "
                    f"top-level secrets (that listing is what redacts the "
                    f"password value from run records)")

    if errors:
        details = "\n".join(f"  - {e}" for e in errors)
        raise ManifestError(f"invalid manifest {path} ({len(errors)} issue(s)):\n{details}")

    return Manifest(
        project=project,
        environments=environments,
        services=services,
        dependencies=dependencies,
        test=test,
        deploy=deploy,
        rollback=rollback,
        read_only_commands=read_only_commands,
        secrets=secrets,
        path=path,
        root=root,
        tasks=tasks,
        resources=resources,
        diagnose=diagnose,
    )


def _parse_project(raw: object, errors: list[str]) -> ProjectSpec:
    if raw is None:
        errors.append("project.name: required (manifest has no 'project' section)")
        return ProjectSpec(name="unknown")
    if not isinstance(raw, dict):
        errors.append("project: must be a mapping")
        return ProjectSpec(name="unknown")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        errors.append("project.name: required, non-empty string")
        name = "unknown"
    version_command = raw.get("version_command")
    if version_command is not None and (
        not isinstance(version_command, str) or not version_command.strip()
    ):
        errors.append("project.version_command: must be a non-empty string")
        version_command = None
    unknown = set(raw) - {"name", "description", "version_command", "team"}
    for key in unknown:
        errors.append(f"project.{key}: unknown field")
    team = raw.get("team")
    if team is not None and (not isinstance(team, str) or not team.strip()):
        errors.append("project.team: must be a non-empty string")
        team = None
    return ProjectSpec(name=name, description=raw.get("description"),
                       version_command=version_command,
                       team=team if isinstance(team, str) and team.strip() else None)


def _parse_platform(label: str, body: dict, errors: list[str]) -> str | None:
    if "platform" not in body:
        return None
    value = body["platform"]
    if value not in ("windows", "posix"):
        errors.append(f"{label}.platform: expected windows or posix")
        return None
    return value


def _parse_environments(raw: object, errors: list[str]) -> dict[str, EnvironmentSpec]:
    if not isinstance(raw, dict) or not raw:
        errors.append("environments: required, at least one environment (e.g. dev)")
        return {}
    envs: dict[str, EnvironmentSpec] = {}
    for name, body in raw.items():
        if not isinstance(body, dict):
            errors.append(f"environments.{name}: must be a mapping")
            continue
        for key in body:
            if key not in {"type", "protected", "host", "user", "port", "workdir",
                           "hosts", "env", "bastion", "connect_timeout",
                           "retries", "multiplex", "password_env",
                           "two_person_approval", "platform"}:
                errors.append(f"environments.{name}.{key}: unknown field")
        etype = body.get("type")
        if etype not in ENV_TYPES:
            errors.append(
                f"environments.{name}.type: unknown environment type {etype!r} "
                f"(expected one of {sorted(ENV_TYPES)})"
            )
            etype = "local"
        protected = bool(body.get("protected", False)) or name in PROTECTED_NAMES
        hosts_raw = body.get("hosts") or {}
        hosts: dict[str, HostSpec] = {}
        if isinstance(hosts_raw, dict):
            for role, hbody in hosts_raw.items():
                if not isinstance(hbody, dict) or "host" not in hbody:
                    errors.append(f"environments.{name}.hosts.{role}: must be a mapping with 'host'")
                    continue
                for key in hbody:
                    if key not in {"host", "user", "port", "workdir", "env",
                                   "bastion", "connect_timeout", "retries",
                                   "multiplex", "password_env", "platform"}:
                        errors.append(
                            f"environments.{name}.hosts.{role}.{key}: unknown field")
                hosts[role] = HostSpec(
                    host=str(hbody["host"]),
                    platform=_parse_platform(f"environments.{name}.hosts.{role}", hbody, errors),
                    user=hbody.get("user"),
                    port=int(hbody.get("port", 22)),
                    workdir=hbody.get("workdir"),
                    env=_parse_env_mapping(
                        f"environments.{name}.hosts.{role}.env", hbody.get("env"), errors
                    ),
                    bastion=_parse_ssh_knob(
                        f"environments.{name}.hosts.{role}", hbody, "bastion", errors),
                    connect_timeout=_parse_ssh_knob(
                        f"environments.{name}.hosts.{role}", hbody, "connect_timeout", errors),
                    retries=_parse_ssh_knob(
                        f"environments.{name}.hosts.{role}", hbody, "retries", errors),
                    multiplex=_parse_ssh_knob(
                        f"environments.{name}.hosts.{role}", hbody, "multiplex", errors),
                    password_env=_parse_password_env(
                        f"environments.{name}.hosts.{role}", hbody, errors, etype),
                )
        envs[name] = EnvironmentSpec(
            name=name,
            type=str(etype),
            platform=_parse_platform(f"environments.{name}", body, errors),
            protected=protected,
            host=body.get("host"),
            user=body.get("user"),
            port=int(body.get("port", 22)),
            workdir=body.get("workdir"),
            hosts=hosts,
            env=_parse_env_mapping(f"environments.{name}.env", body.get("env"), errors),
            bastion=_parse_ssh_knob(
                f"environments.{name}", body, "bastion", errors),
            connect_timeout=_parse_ssh_knob(
                f"environments.{name}", body, "connect_timeout", errors),
            retries=_parse_ssh_knob(
                f"environments.{name}", body, "retries", errors),
            multiplex=_parse_ssh_knob(
                f"environments.{name}", body, "multiplex", errors),
            password_env=_parse_password_env(
                f"environments.{name}", body, errors, etype),
            two_person_approval=bool(body.get("two_person_approval", False)),
        )
        if etype == "local":
            native = target_platform(envs[name])
            if envs[name].platform not in (None, native):
                errors.append(f"environments.{name}.platform: local platform is {native}")
            for role, host in hosts.items():
                if host.platform not in (None, native):
                    errors.append(f"environments.{name}.hosts.{role}.platform: local platform is {native}")
    return envs


def _parse_ssh_knob(label: str, body: dict, key: str,
                    errors: list[str]) -> object:
    """One SSH hardening knob: bastion str, connect_timeout
    positive int, retries int 0-3, multiplex bool. None when undeclared."""
    value = body.get(key)
    if value is None:
        return None
    if key == "bastion":
        if not isinstance(value, str) or not value.strip():
            errors.append(f"{label}.{key}: must be a non-empty string "
                          f"(user@host[:port])")
        return value
    if key == "multiplex":
        if not isinstance(value, bool):
            errors.append(f"{label}.{key}: must be true or false")
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append(f"{label}.{key}: must be an integer")
        return None
    if key == "connect_timeout" and value <= 0:
        errors.append(f"{label}.{key}: must be a positive integer (seconds)")
        return None
    if key == "retries" and not 0 <= value <= 3:
        errors.append(f"{label}.{key}: must be an integer 0-3 "
                      f"(connection-level failures only)")
        return None
    return value


def _parse_password_env(label: str, body: dict, errors: list[str],
                        etype: str) -> str | None:
    """Password auth reference: an OPERATOR env var name — the
    value never enters the manifest. ssh environments only; the name must
    also be listed under top-level secrets (cross-checked after the full
    parse, where secrets are known)."""
    value = body.get("password_env")
    if value is None:
        return None
    if etype != "ssh":
        errors.append(f"{label}.password_env: only valid for type: ssh environments")
        return None
    if not isinstance(value, str) or not _ENV_NAME_RE.match(value):
        errors.append(f"{label}.password_env: must be a valid environment variable name")
        return None
    return value


def _parse_services(
    raw: object, environments: dict[str, EnvironmentSpec], errors: list[str]
) -> dict[str, ServiceSpec]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append("services: must be a mapping of service name -> spec")
        return {}
    # A host role is valid if any environment defines it; at execution time the
    # role resolves against the target environment (falling back to the
    # environment's own host when it defines no roles).
    known_roles = {role for env in environments.values() for role in env.hosts}
    services: dict[str, ServiceSpec] = {}
    for name, body in raw.items():
        if not isinstance(body, dict):
            errors.append(f"services.{name}: must be a mapping")
            continue
        for key in body:
            if key not in {"type", "health", "logs", "host", "environments"}:
                errors.append(f"services.{name}.{key}: unknown field")
        health = _parse_health(name, body.get("health"), errors)
        logs_raw = body.get("logs")
        logs = None
        if logs_raw is not None:
            if not isinstance(logs_raw, dict):
                errors.append(f"services.{name}.logs: must be a mapping")
            else:
                for key in logs_raw:
                    if key not in {"paths", "command"}:
                        errors.append(f"services.{name}.logs.{key}: unknown field")
                has_paths = isinstance(logs_raw.get("paths"), list)
                has_command = isinstance(logs_raw.get("command"), str) \
                    and bool(logs_raw.get("command"))
                if has_paths and has_command:
                    errors.append(f"services.{name}.logs: 'paths' and 'command' "
                                  f"are mutually exclusive")
                elif has_paths:
                    entries = [str(p) for p in logs_raw["paths"]]
                    if any(not p.strip() for p in entries):
                        errors.append(f"services.{name}.logs.paths: "
                                      f"entries must be non-empty")
                    else:
                        logs = LogsSpec(paths=entries)
                elif has_command:
                    logs = LogsSpec(command=str(logs_raw["command"]))
                else:
                    errors.append(f"services.{name}.logs: declare either a "
                                  f"'paths' list or a 'command' string")
        host_role = body.get("host")
        if host_role is not None and host_role not in known_roles:
            errors.append(
                f"services.{name}.host: unknown host role {host_role!r} "
                f"(defined roles: {sorted(known_roles) or 'none'})"
            )
        env_scopes = body.get("environments")
        if env_scopes is not None:
            if (not isinstance(env_scopes, list) or not env_scopes
                    or not all(isinstance(e, str) and e for e in env_scopes)):
                errors.append(f"services.{name}.environments: must be a "
                              f"non-empty list of environment names")
                env_scopes = None
            else:
                unknown = sorted({e for e in env_scopes if e not in environments})
                if unknown:
                    errors.append(
                        f"services.{name}.environments: unknown environment(s) "
                        f"{', '.join(unknown)} "
                        f"(defined: {', '.join(sorted(environments)) or 'none'})")
                    env_scopes = None
        services[name] = ServiceSpec(
            name=name,
            type=str(body.get("type", "process")),
            health=health,
            logs=logs,
            host=host_role,
            environments=env_scopes if env_scopes else None,
        )
    return services


def _parse_health(service: str, raw: object, errors: list[str]) -> HealthSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append(f"services.{service}.health: must be a mapping")
        return None
    for key in raw:
        if key not in {"type", "url", "pattern", "port", "command"}:
            errors.append(f"services.{service}.health.{key}: unknown field")
    htype = raw.get("type")
    if htype not in HEALTH_TYPES:
        errors.append(
            f"services.{service}.health.type: unknown health type {htype!r} "
            f"(expected one of {sorted(HEALTH_TYPES)})"
        )
        return None
    required = HEALTH_REQUIRED_FIELDS[htype]
    if raw.get(required) in (None, ""):
        errors.append(
            f"services.{service}.health: type {htype!r} requires '{required}'"
        )
    return HealthSpec(
        type=str(htype),
        url=raw.get("url"),
        pattern=raw.get("pattern"),
        port=raw.get("port"),
        command=raw.get("command"),
    )


def _parse_dependencies(raw: object, errors: list[str]) -> list[DependencySpec]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("dependencies: must be a list")
        return []
    deps: list[DependencySpec] = []
    for item in raw:
        if isinstance(item, str):
            deps.append(DependencySpec(name=item, check=None))
        elif isinstance(item, dict) and "name" in item:
            unknown = set(item) - {"name", "check"}
            for key in unknown:
                errors.append(f"dependencies[{item.get('name')}].{key}: unknown field")
            deps.append(DependencySpec(name=str(item["name"]), check=item.get("check")))
        else:
            errors.append(f"dependencies: items must be a name or a mapping with 'name', got {item!r}")
    return deps


# Task names become evidence filenames (evidence/<task>-output.txt), so
# they are restricted to filename-safe characters.
_TASK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# password_env holds an operator env var NAME — the value never
# enters the manifest.
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _parse_timeout(label: str, raw: dict, errors: list[str]) -> int:
    value = raw.get("timeout", 300)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        errors.append(f"{label}.timeout: must be a positive integer (seconds)")
        return 300
    return value


def _parse_action(name: str, raw: object, errors: list[str]) -> ActionSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append(f"{name}: must be a mapping with 'command'")
        return None
    for key in raw:
        if key not in {"command", "timeout"}:
            errors.append(f"{name}.{key}: unknown field")
    command = raw.get("command")
    if not isinstance(command, str) or not command.strip():
        errors.append(f"{name}.command: required, non-empty string")
        return None
    return ActionSpec(command=command, timeout=_parse_timeout(name, raw, errors))


def _parse_env_mapping(label: str, raw: object, errors: list[str]) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append(f"{label}: must be a mapping of VAR=value")
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key or not isinstance(value, str):
            errors.append(f"{label}: keys and values must be non-empty strings")
            return {}
        out[key] = value
    return out


def _parse_tasks(raw: object, errors: list[str]) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not raw:
        errors.append("tasks: must be a non-empty mapping of name -> {command, ...}")
        return {}
    tasks: dict[str, TaskSpec] = {}
    for name, body in raw.items():
        if not isinstance(name, str) or not _TASK_NAME_RE.match(name):
            errors.append(f"tasks.{name!r}: invalid task name (letters, digits, "
                          f"dot, dash, underscore; must start alphanumeric — "
                          f"the name becomes evidence filenames)")
            continue
        if name in RESERVED_TASK_NAMES:
            errors.append(f"tasks.{name}: reserved name (built-in subcommand)")
            continue
        if not isinstance(body, dict):
            errors.append(f"tasks.{name}: must be a mapping with 'command'")
            continue
        for key in body:
            if key not in {"command", "timeout", "verify"}:
                errors.append(f"tasks.{name}.{key}: unknown field")
        command = body.get("command")
        if not isinstance(command, str) or not command.strip():
            errors.append(f"tasks.{name}.command: required, non-empty string")
            continue
        verify = body.get("verify")
        if verify is not None and verify != "health":
            errors.append(f"tasks.{name}.verify: only 'health' is supported")
            continue
        tasks[name] = TaskSpec(command=command,
                               timeout=_parse_timeout(f"tasks.{name}", body, errors),
                               verify=verify)
    return tasks


def _parse_resources(raw: object, errors: list[str]) -> ResourcesSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append("resources: must be a mapping")
        return None
    for key in raw:
        if key not in {"disk"}:
            errors.append(f"resources.{key}: unknown field")
    disk_raw = raw.get("disk")
    if disk_raw is None:
        return ResourcesSpec(disk=[])
    if not isinstance(disk_raw, list):
        errors.append("resources.disk: must be a list of {path, warn_percent}")
        return ResourcesSpec(disk=[])
    rules: list[DiskRule] = []
    for item in disk_raw:
        if not isinstance(item, dict) or not item.get("path"):
            errors.append("resources.disk: each entry must be a mapping with 'path'")
            continue
        for key in item:
            if key not in {"path", "warn_percent"}:
                errors.append(f"resources.disk[{item.get('path')}].{key}: unknown field")
        wp = item.get("warn_percent", 85)
        if isinstance(wp, bool) or not isinstance(wp, int):
            errors.append(f"resources.disk[{item.get('path')}].warn_percent: "
                          f"must be an integer")
            continue
        rules.append(DiskRule(path=str(item["path"]), warn_percent=wp))
    return ResourcesSpec(disk=rules)


def _parse_diagnose(raw: object, errors: list[str]) -> DiagnoseSpec | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append("diagnose: must be a mapping")
        return None
    for key in raw:
        if key not in {"facts"}:
            errors.append(f"diagnose.{key}: unknown field")
    facts_raw = raw.get("facts")
    if facts_raw is None:
        return DiagnoseSpec(facts=[])
    if not isinstance(facts_raw, list):
        errors.append("diagnose.facts: must be a list of {name, command}")
        return DiagnoseSpec(facts=[])
    facts: list[FactSpec] = []
    for item in facts_raw:
        if not isinstance(item, dict) or not item.get("name") or not item.get("command"):
            errors.append("diagnose.facts: each entry must be a mapping "
                          "with 'name' and 'command'")
            continue
        for key in item:
            if key not in {"name", "command"}:
                errors.append(f"diagnose.facts.{item.get('name')}.{key}: unknown field")
        facts.append(FactSpec(name=str(item["name"]), command=str(item["command"])))
    return DiagnoseSpec(facts=facts)


def _parse_str_list(name: str, raw: object, errors: list[str]) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        errors.append(f"{name}: must be a list of strings")
        return []
    return list(raw)
