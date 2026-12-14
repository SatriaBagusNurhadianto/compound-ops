"""Health checker: probe services/dependencies, aggregate READY/DEGRADED/FAILED.

All probes are read-only commands executed through the injected Executor, so
health runs identically in READ mode locally or over SSH.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass, field

from compoundops.executor.base import Executor
from compoundops.health.probes import disk_command, disk_percent, ps_literal
from compoundops.models.manifest import (
    DiskRule,
    Manifest,
    ServiceSpec,
    service_scope,
    target_platform,
)

_DISK_WARN_PERCENT = 85


def _disk_rules(manifest: Manifest) -> list[DiskRule]:
    """Declared disk rules, or the legacy single default (df -h . @ 85%)."""
    if manifest.resources and manifest.resources.disk:
        return manifest.resources.disk
    return [DiskRule(path=".", warn_percent=_DISK_WARN_PERCENT)]


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | FAIL | WARN
    detail: str
    command: str | None = None

    def to_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "detail": self.detail,
                "command": self.command}


@dataclass
class ServiceHealth:
    name: str
    status: str  # READY | DEGRADED | FAILED
    checks: list[CheckResult] = field(default_factory=list)
    host: str = ""  # declared host role ("" = environment primary target)

    def to_dict(self) -> dict:
        return {"name": self.name, "status": self.status, "host": self.host,
                "checks": [c.to_dict() for c in self.checks]}


@dataclass
class DependencyHealth:
    name: str
    check: CheckResult | None = None

    def to_dict(self) -> dict:
        return {"name": self.name,
                "check": self.check.to_dict() if self.check else None}


@dataclass
class HealthReport:
    overall: str
    services: list[ServiceHealth]
    dependencies: list[DependencyHealth]
    resources: dict
    warnings: list[str]

    def service(self, name: str) -> ServiceHealth:
        return next(s for s in self.services if s.name == name)

    def to_dict(self) -> dict:
        return {
            "overall": self.overall,
            "services": [s.to_dict() for s in self.services],
            "dependencies": [d.to_dict() for d in self.dependencies],
            "resources": self.resources,
            "warnings": self.warnings,
        }


def parse_disk_percent(df_output: str) -> int | None:
    """Parse the Capacity column of `df -h` output (last data line)."""
    return disk_percent(df_output, "posix")


def check_health(
    manifest: Manifest, env_name: str, executor: Executor, *,
    service_executor=None,
) -> HealthReport:
    """service_executor: optional Callable[[ServiceSpec], Executor] routing
    each service to its declared host role (multi-host); the
    primary executor covers dependencies and resources either way."""
    services: list[ServiceHealth] = []
    env = manifest.environments[env_name]
    for service in manifest.services.values():
        reason = service_scope(service, env)
        if reason is not None:
            # out of scope for this environment: visible in the
            # report, but not probed and not counted against overall
            services.append(ServiceHealth(
                name=service.name,
                status="SKIPPED",
                checks=[CheckResult(name="scope", status="PASS", detail=reason)],
                host=service.host or "",
            ))
            continue
        routed = service_executor(service) if service_executor else executor
        services.append(check_service(service, routed, platform=target_platform(env, service.host)))

    dependencies: list[DependencyHealth] = []
    for dep in manifest.dependencies:
        if dep.check:
            result = executor.run(dep.check, timeout=30)
            dependencies.append(DependencyHealth(
                name=dep.name,
                check=CheckResult(
                    name=dep.name,
                    status="PASS" if result.ok else "FAIL",
                    detail=f"exit={result.exit_code} {' '.join(result.stderr.split())[:120]}",
                    command=dep.check,
                ),
            ))
        else:
            dependencies.append(DependencyHealth(
                name=dep.name,
                check=CheckResult(name=dep.name, status="PASS",
                                  detail="declared without check (not verified)"),
            ))

    disk_paths: list[dict] = []
    warnings: list[str] = []
    max_percent: int | None = None
    first_raw = ""
    platform = target_platform(env)
    for rule in _disk_rules(manifest):
        result = executor.run(disk_command(rule.path, platform), timeout=30)
        percent = disk_percent(result.stdout, platform) if result.ok else None
        if percent is None and platform == "windows":
            warnings.append(f"disk usage unavailable on {rule.path}")
        disk_paths.append({"path": rule.path, "percent": percent,
                           "warn_percent": rule.warn_percent})
        if not first_raw:
            first_raw = result.stdout.strip()[-500:]
        if percent is not None:
            max_percent = percent if max_percent is None else max(max_percent, percent)
            if percent >= rule.warn_percent:
                warnings.append(f"disk usage {percent}% on {rule.path} "
                                f"(threshold {rule.warn_percent}%)")
    resources = {
        "disk_percent": max_percent,
        "disk_raw": first_raw,
        "disk_paths": disk_paths,
    }

    overall = _aggregate(services, dependencies, warnings)
    return HealthReport(overall=overall, services=services, dependencies=dependencies,
                        resources=resources, warnings=warnings)


def health_command(service: ServiceSpec, *, platform: str = "posix") -> str | None:
    """The read-only probe command for a service's declared health check."""
    health = service.health
    if health is None:
        return None
    if platform == "windows":
        if health.type == "http":
            return (
                f"$req = [Net.HttpWebRequest]::Create({ps_literal(health.url)}); "
                "$req.Timeout = 5000; $req.AllowAutoRedirect = $false; "
                "try { $res = $req.GetResponse() } "
                "catch [Net.WebException] { $res = $_.Exception.Response; if (!$res) { throw } }; "
                "try { [int]$res.StatusCode } finally { $res.Close() }"
            )
        if health.type == "process":
            pattern = ps_literal(health.pattern or service.name)
            return ("$found = Get-CimInstance Win32_Process | Where-Object { "
                    f"$_.ProcessId -ne $PID -and $_.CommandLine -match {pattern} }}; "
                    "if (!$found) { exit 1 }")
        if health.type == "port":
            return ("$tcp = [Net.Sockets.TcpClient]::new(); try { "
                    f"$tcp.Connect('127.0.0.1', [int]{ps_literal(str(health.port))}) "
                    "} finally { $tcp.Dispose() }")
    if health.type == "http":
        return f"curl -sS -o /dev/null -w '%{{http_code}}' --max-time 5 {health.url}"
    if health.type == "process":
        return f"pgrep -f {shlex.quote(health.pattern or service.name)}"
    if health.type == "port":
        return f"nc -z 127.0.0.1 {health.port}"
    if health.type == "command":
        return health.command or "true"
    return None


def check_service(service: ServiceSpec, executor: Executor, *, platform: str = "posix") -> ServiceHealth:
    health = service.health
    if health is None:
        return ServiceHealth(
            name=service.name,
            status="READY",
            checks=[CheckResult(name="health", status="PASS",
                                detail="no health check declared for this service")],
            host=service.host or "",
        )
    cmd = health_command(service, platform=platform)
    result = executor.run(cmd, timeout=60)
    if health.type == "http":
        if not result.ok:
            check = CheckResult(name="http", status="FAIL",
                                detail=f"{'HTTP probe' if platform == 'windows' else 'curl'} exit={result.exit_code}: "
                                       f"{' '.join(result.stderr.split())[:120]}",
                                command=cmd)
        else:
            code = result.stdout.strip()
            if not code and platform != "windows":
                # curl exited 0 but printed no status code; treat as reachable
                check = CheckResult(name="http", status="PASS",
                                    detail=f"reachable (exit 0, no status code) {health.url}",
                                    command=cmd)
            else:
                ok_code = code[:1] in ("2", "3")
                check = CheckResult(
                    name="http",
                    status="PASS" if ok_code else "FAIL",
                    detail=f"HTTP {code} from {health.url}",
                    command=cmd,
                )
    elif health.type == "process":
        check = CheckResult(
            name="process",
            status="PASS" if result.ok else "FAIL",
            detail=f"pattern {health.pattern!r} "
                   f"{'matched' if result.ok else 'not matched (exit=' + str(result.exit_code) + ')'}",
            command=cmd,
        )
    elif health.type == "port":
        check = CheckResult(
            name="port",
            status="PASS" if result.ok else "FAIL",
            detail=f"port {health.port} {'open' if result.ok else 'closed'}",
            command=cmd,
        )
    else:  # command
        check = CheckResult(
            name="command",
            status="PASS" if result.ok else "FAIL",
            detail=f"exit={result.exit_code} "
                   f"{' '.join((result.stdout + result.stderr).split())[:120]}",
            command=cmd,
        )
    status = "FAILED" if check.status == "FAIL" else ("DEGRADED" if check.status == "WARN" else "READY")
    return ServiceHealth(name=service.name, status=status, checks=[check],
                         host=service.host or "")


def _aggregate(
    services: list[ServiceHealth],
    dependencies: list[DependencyHealth],
    warnings: list[str],
) -> str:
    # SKIPPED services are out of scope: they do not affect overall
    if any(s.status == "FAILED" for s in services):
        return "FAILED"
    dep_failed = any(d.check and d.check.status == "FAIL" for d in dependencies)
    if dep_failed or any(s.status == "DEGRADED" for s in services) or warnings:
        return "DEGRADED"
    return "READY"


def memory_probes(os_fact: str) -> tuple[str, str | None]:
    """Memory fact probes chosen by the os fact: Linux hosts
    never run macOS-only vm_stat, Darwin hosts never run free; unknown or
    unavailable keeps the legacy try-both order."""
    if "Darwin" in os_fact:
        return ("vm_stat", None)
    if "Linux" in os_fact:
        return ("free -m", None)
    return ("free -m", "vm_stat")
