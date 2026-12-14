"""health workflow: structured health report (overall/services/deps/resources)."""

from __future__ import annotations

from compoundops.health.checker import check_health
from compoundops.models.run import RunStatus, RunStep
from compoundops.safety.policy import check_workflow
from compoundops.workflow.base import WorkflowContext, WorkflowResult


def run(ctx: WorkflowContext) -> WorkflowResult:
    ok, reason = check_workflow("health", ctx.mode)
    if not ok:
        return WorkflowResult(RunStatus.blocked, 2, {"blocked": reason}, [reason])

    report = check_health(ctx.manifest, ctx.env_name, ctx.executor,
                          service_executor=ctx.executor_for)
    ctx.recorder.add_step(RunStep(
        "health", "successful",
        f"overall={report.overall} services={len(report.services)} "
        f"dependencies={len(report.dependencies)}",
    ))
    ctx.recorder.add_json_evidence("health.json", report.to_dict())
    run_status = RunStatus.successful if report.overall != "FAILED" else RunStatus.failed
    ctx.recorder.finish(
        run_status,
        problems=[f"health status {report.overall}"] if report.overall != "READY" else [],
        resolution=f"health status: {report.overall}",
    )
    human = [f"health {ctx.manifest.project.name}/{ctx.env_name}: {report.overall}"]
    for service in report.services:
        detail = service.checks[0].detail if service.checks else ""
        role = f" [{service.host}]" if service.host else ""
        human.append(f"  {service.name}{role}: {service.status} — {detail}")
    for dep in report.dependencies:
        if dep.check and dep.check.status == "FAIL":
            human.append(f"  ! dependency {dep.name}: {dep.check.detail}")
    for warning in report.warnings:
        human.append(f"  ! {warning}")
    human.append(f"  run record: {ctx.recorder.run_dir}")
    return WorkflowResult(
        run_status, 1 if report.overall == "FAILED" else 0, report.to_dict(), human
    )
