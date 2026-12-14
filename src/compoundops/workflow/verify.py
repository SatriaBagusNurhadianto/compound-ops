"""verify workflow: health + critical-log scan -> READY/DEGRADED/FAILED."""

from __future__ import annotations

import re

from compoundops.health.checker import check_health
from compoundops.health.probes import log_tail
from compoundops.models.manifest import service_scope, target_platform
from compoundops.models.run import RunStatus, RunStep
from compoundops.safety.policy import check_workflow
from compoundops.workflow.base import WorkflowContext, WorkflowResult

_ERROR_PATTERN = re.compile(r"error|fatal|traceback|exception|critical", re.IGNORECASE)


def run(ctx: WorkflowContext) -> WorkflowResult:
    ok, reason = check_workflow("verify", ctx.mode)
    if not ok:
        return WorkflowResult(RunStatus.blocked, 2, {"blocked": reason}, [reason])

    report = check_health(ctx.manifest, ctx.env_name, ctx.executor,
                          service_executor=ctx.executor_for)

    findings = []
    for service in ctx.manifest.services.values():
        if service_scope(service, ctx.env) is not None:
            continue  # out of scope for this environment
        if not service.logs:
            continue
        channels: list[tuple[str, str]] = []  # (label, command)
        if service.logs.paths:
            channels += [(f"path {p}", log_tail(p, target_platform(ctx.env, service.host)))
                         for p in service.logs.paths]
        if service.logs.command:
            channels.append((f"command `{service.logs.command}`",
                             service.logs.command))
        for label, cmd in channels:
            result = ctx.executor_for(service).run(cmd, timeout=30)
            hits = [ln.strip()[:200]
                    for ln in (result.stdout + "\n" + result.stderr).splitlines()
                    if _ERROR_PATTERN.search(ln)][:5]
            if not result.ok and target_platform(ctx.env, service.host) == "windows":
                hits = ["log unavailable: " + (result.stderr.strip()[:200] or str(result.exit_code))]
            if hits:
                findings.append({"service": service.name, "channel": label,
                                 "lines": hits})
    ctx.recorder.add_step(RunStep("health", "successful",
                                  f"overall={report.overall}"))
    ctx.recorder.add_step(RunStep("logs", "successful",
                                  f"{len(findings)} service(s) with error lines"))

    status = report.overall
    if findings and status != "FAILED":
        status = "DEGRADED"
    payload = {"status": status, "health": report.to_dict(), "log_findings": findings}
    ctx.recorder.add_json_evidence("verify.json", payload)

    run_status = RunStatus.successful if status != "FAILED" else RunStatus.failed
    ctx.recorder.finish(
        run_status,
        problems=[f"verification status {status}"] if status != "READY" else [],
        resolution=f"verified status: {status}",
    )
    human = [f"verify {ctx.manifest.project.name}/{ctx.env_name}: {status}"]
    for finding in findings:
        human.append(f"  ! {finding['service']}: errors in {finding['channel']}")
    human.append(f"  run record: {ctx.recorder.run_dir}")
    return WorkflowResult(run_status, 1 if status == "FAILED" else 0,
                          ctx.recorder.redact_data(payload), human)
