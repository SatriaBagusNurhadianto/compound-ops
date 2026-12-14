"""Evidence collector: the deterministic half of diagnosis.

Collects a read-only evidence bundle so the AGENT can reason over facts
(evidence before diagnosis; the CLI never "sees error -> auto-fix").
Bundle: service probes, log tails, dependency state, system facts, recent
deploy/test runs ("check recent deployments first"), and recalled
experiences (candidates included — the freshest lesson is often unreviewed).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from compoundops.executor.base import Executor
from compoundops.health.checker import check_service, memory_probes
from compoundops.models.execution import ExecStatus
from compoundops.models.manifest import Manifest, ServiceSpec, service_scope
from compoundops.run.recorder import RunRecorder
from compoundops.workflow.base import elide, full_evidence_text

_TAIL_LINES = 50
_RECENT_RUN_TASKS = {"deploy", "test", "rollback"}
_RECENT_RUN_LIMIT = 3


def _bounded(value: str, limit: int, evidence_name: str,
             recorder: RunRecorder | None) -> str:
    """Head preview for the bundle. When the output is long, keep the full
    output in an evidence file and leave a pointer in place — eliding the
    middle dropped container rows exactly when they were needed."""
    if len(value) <= limit:
        return value
    if recorder is None:
        return elide(value, limit)
    path = recorder.add_evidence(evidence_name, full_evidence_text(value))
    rel = path.relative_to(recorder.run_dir)
    return (f"{value[:limit]}\n<elided in bundle; full output: {rel} "
            f"({len(value)} bytes)>")


@dataclass
class DiagnoseBundle:
    symptom: str
    service: str | None
    environment: str
    collected_at: str
    facts: dict
    facts_failed: list[str] = field(default_factory=list)
    services: list[dict] = field(default_factory=list)
    services_skipped: list[dict] = field(default_factory=list)
    dependencies: list[dict] = field(default_factory=list)
    recent_runs: list[dict] = field(default_factory=list)
    recalled: list[dict] = field(default_factory=list)

    @property
    def failing_signals(self) -> list[str]:
        signals = [f"fact {name} failed to run" for name in self.facts_failed]
        signals += [f"service {s['name']} unhealthy ({s['status']})"
                   for s in self.services if s["status"] == "FAILED"]
        signals += [f"dependency {d['name']} unreachable"
                    for d in self.dependencies
                    if d.get("status") == "FAIL"]
        ended = {"failed": "failed", "timeout": "timed out", "error": "errored"}
        for r in self.recent_runs:
            word = ended.get(r.get("status"))
            if word is None:
                continue
            detail = (f" ({'; '.join(r['problems'])[:120]})"
                      if r.get("problems") else "")
            signals.append(f"recent {r['task']} run {r['id']} {word}{detail}")
        return signals

    def to_dict(self) -> dict:
        return {
            "symptom": self.symptom,
            "service": self.service,
            "environment": self.environment,
            "collected_at": self.collected_at,
            "facts": self.facts,
            "facts_failed": self.facts_failed,
            "services": self.services,
            "services_skipped": self.services_skipped,
            "dependencies": self.dependencies,
            "recent_runs": self.recent_runs,
            "recalled": self.recalled,
            "failing_signals": self.failing_signals,
        }


def collect_evidence(
    manifest: Manifest,
    env_name: str,
    executor: Executor,
    *,
    service: str | None = None,
    symptom: str = "",
    recalled: list[dict] | None = None,
    recorder: RunRecorder | None = None,
    service_executor=None,
) -> DiagnoseBundle:
    """Collect the read-only evidence bundle. With a recorder, outputs that
    outgrow their bundle preview are also written whole to evidence files.
    service_executor routes each service's probes/logs to its declared host
    role (multi-host); manifest facts stay on the primary."""
    bundle = DiagnoseBundle(
        symptom=symptom,
        service=service,
        environment=env_name,
        collected_at=datetime.now().astimezone().isoformat(timespec="seconds"),
        facts={},
        recalled=recalled if recalled is not None else _recall(manifest, env_name, service, symptom),
    )
    for name, (primary, fallback) in {
        "os": ("uname -a", None),
        "disk": ("df -h .", None),
        # no shell operators: READ-mode safe, in-Python fallback
    }.items():
        value = "(unavailable)"
        for cmd in (primary, fallback):
            if cmd is None:
                continue
            result = executor.run(cmd, timeout=30)
            if result.ok:
                value = _bounded(result.stdout or result.stderr, 2000,
                                 f"facts/{name}.txt", recorder)
                break
        bundle.facts[name] = value

    # os-aware memory probe: Linux never runs macOS-only vm_stat
    value = "(unavailable)"
    for cmd in memory_probes(bundle.facts.get("os", "")):
        result = executor.run(cmd, timeout=30)
        if result.ok:
            value = _bounded(result.stdout or result.stderr, 2000,
                             "facts/memory.txt", recorder)
            break
    bundle.facts["memory"] = value

    if manifest.diagnose:
        for fact in manifest.diagnose.facts:
            result = executor.run(fact.command, timeout=30)
            if result.ok:
                bundle.facts[fact.name] = _bounded(
                    result.stdout or result.stderr or "(no output)", 2000,
                    f"facts/{fact.name}.txt", recorder)
            else:
                reason = (result.stderr.strip().splitlines()[0][:120]
                          if result.stderr.strip() else f"exit={result.exit_code}")
                bundle.facts[fact.name] = f"(command failed: {reason})"
                if result.status in (ExecStatus.error, ExecStatus.timeout):
                    # never executed (guard block / timeout): a collection
                    # failure, not evidence about the target
                    bundle.facts_failed.append(fact.name)

    env = manifest.environments[env_name]
    if service is not None:
        targets = [manifest.services[service]]
    else:
        # only services in scope for this environment; skipped
        # ones stay visible in the bundle with their reason
        targets = [svc for svc in manifest.services.values()
                   if service_scope(svc, env) is None]
        bundle.services_skipped = [
            {"name": svc.name, "reason": service_scope(svc, env)}
            for svc in manifest.services.values()
            if service_scope(svc, env) is not None
        ]
    for svc in targets:
        routed = service_executor(svc) if service_executor else executor
        bundle.services.append(_probe_service(svc, routed, recorder))

    for dep in manifest.dependencies:
        if dep.check:
            result = executor.run(dep.check, timeout=30)
            bundle.dependencies.append({
                "name": dep.name, "status": "PASS" if result.ok else "FAIL",
                "detail": f"exit={result.exit_code}",
            })
        else:
            bundle.dependencies.append(
                {"name": dep.name, "status": "PASS", "detail": "declared without check"})

    bundle.recent_runs = _recent_runs(manifest.root, set(manifest.tasks))
    return bundle


def _recall(manifest: Manifest, env_name: str, service: str | None,
            symptom: str) -> list[dict]:
    """Recall experiences for this diagnosis; candidates included (labeled)."""
    from compoundops.experience.recall import RecallQuery, recall
    from compoundops.experience.store import ExperienceStore

    store = ExperienceStore.load(manifest.root)
    hits = recall(
        store,
        RecallQuery(
            task="diagnose",
            components=[service] if service else list(manifest.services),
            environment=env_name,
            symptoms=[symptom] if symptom else None,
            keywords=symptom,
        ),
        top=5,
        include_candidates=True,
    )
    return [dict(h.to_dict(), root_cause=h.experience.root_cause,
                 resolution=h.experience.resolution) for h in hits]


def _probe_service(svc: ServiceSpec, executor: Executor,
                   recorder: RunRecorder | None = None) -> dict:
    health = check_service(svc, executor)
    entry = health.to_dict()
    entry["logs"] = []
    channel = 0
    if svc.logs:
        if svc.logs.command:
            channel += 1
            result = executor.run(svc.logs.command, timeout=30)
            if result.ok:
                output = result.stdout or result.stderr or ""
                tail = (_bounded(output, 4000, f"logs/{svc.name}-{channel}.txt",
                                 recorder)
                        if output else "(no output / unreadable)")
            else:
                reason = (result.stderr.strip().splitlines()[0][:120]
                          if result.stderr.strip() else f"exit={result.exit_code}")
                tail = f"(no output: {reason})"
            entry["logs"].append({"command": svc.logs.command, "tail": tail})
        for path in svc.logs.paths:
            channel += 1
            result = executor.run(f"tail -n {_TAIL_LINES} {path}", timeout=30)
            entry["logs"].append({
                "path": path,
                "tail": _bounded(result.stdout or result.stderr, 4000,
                                 f"logs/{svc.name}-{channel}.txt", recorder)
                        or "(no output / unreadable)",
            })
    return entry


def _recent_runs(root: Path, extra_tasks: set[str]) -> list[dict]:
    """Latest deploy/test/rollback runs plus the project's declared tasks."""
    runs: list[dict] = []
    runs_dir = root / ".ops" / "runs"
    if not runs_dir.is_dir():
        return runs
    for run_yaml in sorted(runs_dir.glob("run-*/run.yaml")):
        try:
            data = yaml.safe_load(run_yaml.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            continue
        if data.get("task") in _RECENT_RUN_TASKS | extra_tasks:
            runs.append({
                "id": data.get("id"),
                "task": data.get("task"),
                "status": data.get("status"),
                "finished_at": data.get("finished_at"),
                "problems": data.get("problems") or [],
            })
    runs.sort(key=lambda r: str(r.get("finished_at") or ""), reverse=True)
    return runs[:_RECENT_RUN_LIMIT]


def render_report(bundle: DiagnoseBundle) -> str:
    d = bundle.to_dict()
    lines = [
        "# Diagnose report",
        "",
        f"- **symptom**: {d['symptom'] or '(none given)'}",
        f"- **service**: {d['service'] or 'all'}",
        f"- **environment**: {d['environment']}",
        f"- **collected_at**: {d['collected_at']}",
        f"- **failing signals**: {', '.join(d['failing_signals']) or 'none'}",
        "",
        "## System facts",
    ]
    for name, value in d["facts"].items():
        fact_lines = value.splitlines() or ["?"]
        lines.append(f"- {name}:" if value else f"- ? {name}")
        lines.extend(f"      {ln}" for ln in fact_lines[:20])
        if len(fact_lines) > 20:
            lines.append(f"      ({len(fact_lines) - 20} more lines in bundle)")
            if fact_lines[-1].startswith("<"):  # full-output pointer stays visible
                lines.append(f"      {fact_lines[-1]}")
    lines += ["", "## Services"]
    if (d["symptom"] and not d["failing_signals"]
            and all(svc["status"] == "READY" for svc in d["services"])):
        lines.append("(all services healthy NOW — the symptom may describe a "
                     "transient or past state; see recent runs and service logs)")
    for svc in d["services"]:
        lines.append(f"### {svc['name']}: {svc['status']}")
        for check in svc.get("checks", []):
            lines.append(f"- {check['name']}: {check['status']} — {check['detail']}")
        for log in svc.get("logs", []):
            label = log.get("path") or f"command `{log['command']}`"
            lines.append(f"- log tail {label}:")
            log_lines = log["tail"].splitlines()
            lines.extend(f"      {ln}" for ln in log_lines[:20])
            if len(log_lines) > 20:
                lines.append(f"      ({len(log_lines) - 20} more lines)")
                if log_lines[-1].startswith("<"):  # full-output pointer stays visible
                    lines.append(f"      {log_lines[-1]}")
    if d["services_skipped"]:
        lines += ["", "## Out-of-scope services (not probed)"]
        for s in d["services_skipped"]:
            lines.append(f"- {s['name']}: {s['reason']}")
    lines += ["", "## Dependencies"]
    for dep in d["dependencies"]:
        lines.append(f"- {dep['name']}: {dep['status']} ({dep['detail']})")
    lines += ["", "## Recent deploy/test/rollback runs"]
    if d["recent_runs"]:
        for run in d["recent_runs"]:
            lines.append(f"- {run['id']} [{run['task']}/{run['status']}] "
                         f"finished {run['finished_at']}"
                         + (f" — {run['problems']}" if run["problems"] else ""))
    else:
        lines.append("- (none recorded)")
    lines += ["", "## Recalled experiences"]
    if d["recalled"]:
        for r in d["recalled"]:
            lines.append(
                f"- **{r['id']}** ({r['trust']}, score {r['score']}): {r['title']}")
            lines.append(f"    matched: {', '.join(r['matched']) or '-'}")
            lines.append(f"    root_cause: {r.get('root_cause', '')}"
                         if "root_cause" in r else "")
    else:
        lines.append("- (none)")
    lines += [
        "",
        "## Hypothesis workspace (for the agent / human)",
        "",
        "Evidence before diagnosis: form hypotheses ONLY from the evidence above,",
        "then verify each one before concluding. Propose repairs as a plan",
        "(--mode plan); never mutate the target directly from diagnose.",
        "",
    ]
    return "\n".join(lines)
